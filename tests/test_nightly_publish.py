"""Nightly 的跨作业交接、预发布和重试。所有远端调用均用本地替身。"""

import datetime
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import build, linux_packages, nightly
from scripts import nightly_publish as publish
from scripts import nightly_release as media


class NightlyReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "assets"
        self.inputs = {
            "run_id": "99",
            "attempt": "1",
            "commit": "a" * 40,
            "mode": "public",
        }
        self.run = {
            "repository": {"full_name": media.REPO},
            "head_repository": {"full_name": media.REPO},
            "workflow_id": 15,
            "path": ".github/workflows/nightly.yml",
            "head_branch": "main",
            "head_sha": "a" * 40,
            "event": "schedule",
            "status": "completed",
            "conclusion": "success",
            "id": 99,
            "run_attempt": 1,
            "run_number": 42,
        }
        policy = nightly.selection()["policy"]
        names = {n for recipes in policy["recipes"].values() for n in recipes}
        packages = {
            name: {"version": "0.3.0-alpha.1", "revision": 7, "sha256": "b" * 64}
            for name in names | {"ghrah", "mei", "ghrah-toolchain"}
        }
        linux = {
            "repository": media.REPO,
            "event": "schedule",
            "result": "success",
            "target": build.TARGET,
            "sources": policy["sources"],
            "commit": self.run["head_sha"],
            "serial": 80,
            "linux_revision": 80,
            "run_number": "42",
            "attempt": "1",
            "run_id": "99",
            "revision": 7,
            "version": "0.3.0-alpha.1",
            "date": "2026-12-28",
            "verified": {"packages": packages},
            "publish_mode": "public",
        }
        self.linux = linux
        self.digests = {}
        self.sizes = {}
        for platform, items in [
            ("linux", linux_packages.names("2026.12.28", 80)),
            ("windows", [media.WINDOWS]),
        ]:
            folder = self.root / platform
            folder.mkdir()
            for name in items:
                path = folder / name
                path.write_bytes(name.encode())
                self.digests[name] = build.sha(path)
                self.sizes[name] = path.stat().st_size
            if platform == "linux":
                linux.update(
                    installers_sha256=self.digests.copy(),
                    tested=self.digests.copy(),
                    installer_sizes=self.sizes.copy(),
                )
        self.win = {
            k: linux[k]
            for k in (
                "run_id",
                "run_number",
                "attempt",
                "commit",
                "sources",
                "linux_revision",
                "publish_mode",
                "result",
            )
        }
        self.win.update(
            kind="ghrah-nightly-windows",
            linux_attempt="1",
            native_attempt="1",
            host=linux["sources"]["ghrah-observer"],
            installer_sizes=self.sizes,
            installers_sha256=self.digests,
            files={media.WINDOWS: self.digests[media.WINDOWS]},
            source=dict(packages["ghrah"], id="ghrah", target=build.TARGET),
            profile=dict(packages["ghrah"], id="ghrah", target="windows-x86_64"),
        )
        self.save()
        self.tag = "nightly-2026.12.28.42"

    def save(self):
        path = self.root / "nightly.json"
        build.write(path, self.linux)
        self.win["linux_sha256"] = build.sha(path)
        build.write(self.root / "windows.json", self.win)

    def test_only_main_success_from_same_repository(self):
        media.check_run(self.run, 15)
        for key, value in [
            ("workflow_id", 16),
            ("path", "other.yml"),
            ("head_branch", "topic"),
            ("head_repository", {"full_name": "fork/ghrah"}),
            ("event", "pull_request"),
            ("conclusion", "failure"),
            ("status", "queued"),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                media.check_run(dict(self.run, **{key: value}), 15)

    def test_no_promotion_on_rerun(self):
        batch = dict(
            self.linux,
            policy={},
            locks={},
            observations={k: {"head": v} for k, v in self.linux["sources"].items()},
            publish_mode="off",
        )
        path = self.root / "first"
        build.write(path, batch)
        with (
            patch.dict(os.environ, NIGHTLY_RETRY=str(path)),
            self.assertRaisesRegex(ValueError, "发布范围"),
        ):
            nightly.resolve(
                dict(
                    batch,
                    baseline_sources=batch["sources"],
                    attempt="2",
                    publish_mode="public",
                )
            )

    def test_switch_modes(self):
        with patch.dict(
            os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}, clear=True
        ):
            self.assertEqual(nightly.publish_mode(), "off")
            os.environ["NIGHTLY_DRAFT_ENABLED"] = "true"
            os.environ["NIGHTLY_DRAFT_ONLY"] = "true"
            self.assertEqual(nightly.publish_mode(), "draft")
            publish.authorize("draft")
            with self.assertRaises(ValueError):
                publish.authorize("public")
            os.environ["GITHUB_EVENT_NAME"] = "schedule"
            self.assertEqual(nightly.publish_mode(), "off")
            os.environ["NIGHTLY_PUBLISH_ENABLED"] = "true"
            self.assertEqual(nightly.publish_mode(), "public")
            os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"
            self.assertEqual(nightly.publish_mode(), "draft")
            os.environ["NIGHTLY_PUBLISH"] = "true"
            with self.assertRaisesRegex(ValueError, "互斥"):
                nightly.publish_mode()
            del os.environ["NIGHTLY_DRAFT_ENABLED"]
            del os.environ["NIGHTLY_PUBLISH"]
            with self.assertRaisesRegex(ValueError, "草稿开关"):
                nightly.publish_mode()
            with self.assertRaises(ValueError):
                publish.authorize("draft")
            del os.environ["NIGHTLY_DRAFT_ONLY"]
            self.assertEqual(nightly.publish_mode(), "off")
            os.environ["NIGHTLY_PUBLISH"] = "true"
            self.assertEqual(nightly.publish_mode(), "public")
            del os.environ["NIGHTLY_PUBLISH_ENABLED"]
            with self.assertRaisesRegex(ValueError, "公开开关"):
                nightly.publish_mode()
            os.environ["GITHUB_EVENT_NAME"] = "local"
            self.assertEqual(nightly.publish_mode(), "off")

    def test_dispatch_requires_exact_completed_run(self):
        with (
            patch.object(
                publish.release,
                "api",
                side_effect=[
                    {"id": 15},
                    dict(self.run, status="in_progress", conclusion=None),
                    self.run,
                ],
            ),
            patch.object(publish.time, "sleep") as wait,
        ):
            self.assertEqual(publish.upstream(self.inputs), self.run)
            wait.assert_called_once()
        for key, value in [("run_id", "../1"), ("attempt", "0"), ("commit", "b" * 40)]:
            with (
                patch.object(
                    publish.release, "api", side_effect=[{"id": 15}, self.run]
                ),
                self.assertRaises(ValueError),
            ):
                publish.upstream(dict(self.inputs, **{key: value}))
        with (
            patch.object(
                publish.release,
                "api",
                side_effect=[{"id": 15}, dict(self.run, conclusion="failure")],
            ),
            self.assertRaises(ValueError),
        ):
            publish.upstream(self.inputs)

    def test_linux_serial_advances_without_new_runtime(self):
        now = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        file = self.root / "prior"
        build.write(file, dict(self.linux, history={"allocations": {}, "packages": {}}))
        history = nightly.history.load_history(file)
        self.assertEqual(nightly.history.serial(now, history, local=False), 82)

    def test_cross_attempt_and_cross_platform_rejected(self):
        for key, value in [
            ("native_attempt", "3"),
            ("linux_attempt", "2"),
            ("host", "b" * 40),
            ("publish_mode", "off"),
            ("linux_revision", 82),
            ("result", "failure"),
            ("run_number", "43"),
            ("linux_sha256", "0" * 64),
            ("sources", {}),
        ]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                build.write(self.root / "windows.json", dict(self.win, **{key: value}))
                media.verify(self.run, self.root)
        self.save()
        with self.assertRaises(ValueError):
            media.verify(dict(self.run, run_attempt=2), self.root)

    def test_missing_extra_changed_and_symlink(self):
        p = self.root / "windows" / media.WINDOWS
        saved = p.read_bytes()
        p.unlink()
        with self.assertRaises(ValueError):
            media.verify(self.run, self.root)
        duplicate = self.root / "windows" / "copy.exe"
        duplicate.write_bytes(saved)
        p.write_bytes(saved)
        with self.assertRaises(ValueError):
            media.verify(self.run, self.root)
        p.unlink()
        p.symlink_to(duplicate)
        duplicate.rename(self.root / "copy.exe")
        with self.assertRaises(ValueError):
            media.verify(self.run, self.root)
        p.unlink()
        p.write_bytes(b"x" * len(saved))
        with self.assertRaises(ValueError):
            media.verify(self.run, self.root)

    def test_checksum_files_and_first_release(self):
        tag, linux, expected = media.prepare(self.run, self.root, self.out)
        self.assertEqual(tag, self.tag)
        self.assertEqual(len(expected), 8)
        for name, digest in self.digests.items():
            self.assertEqual((self.out / name).read_bytes(), name.encode())
            self.assertEqual(
                (self.out / (name + ".sha256")).read_bytes(),
                f"{digest}  {name}\n".encode(),
            )
        title, body = media.notes(tag, linux, expected, None)
        self.assertIn("42", title)
        for item in (
            "unstable",
            "首次公开",
            "Linux 包修订 80",
            "主版修订 7",
            *self.digests.values(),
        ):
            self.assertIn(item, body)
        with self.assertRaises(ValueError):
            publish.release.manifest(tag)

    def test_prior_release_and_stale_run(self):
        _, body = media.notes(self.tag, self.linux, self.digests, None)
        prior = {"body": body, "draft": False, "tag_name": self.tag}
        tag = "nightly-2026.12.28.43"
        self.assertEqual(
            media.previous_release([{"tag_name": "2026.12.28"}, prior], tag), prior
        )
        with self.assertRaisesRegex(ValueError, "修订未递增"):
            media.notes(tag, self.linux, self.digests, prior)
        self.linux["linux_revision"] = 82
        self.linux["verified"]["packages"]["ghrah-subject"]["revision"] = 8
        _, body = media.notes(tag, self.linux, self.digests, prior)
        self.assertIn("r7 → 0.3.0-alpha.1 r8", body)
        with self.assertRaisesRegex(ValueError, "更新批次"):
            media.previous_release([dict(prior, tag_name=tag)], self.tag)

    def remote(self):
        self.enterContext(
            patch.dict(
                os.environ, NIGHTLY_PUBLISH_ENABLED="true", NIGHTLY_DRAFT_ENABLED="true"
            )
        )
        self.items = []
        self.uploads = []
        self.patches = 0
        self.files = self.root / "remote"
        self.files.mkdir()
        self.interrupt = False
        self.enterContext(patch.object(publish.release, "api", side_effect=self.api))
        self.enterContext(patch.object(subprocess, "run", side_effect=self.gh))

    def api(self, endpoint, *args):
        if "matching-refs" in endpoint:
            return [
                {
                    "ref": "refs/tags/" + r["tag_name"],
                    "object": {"sha": r["target_commitish"]},
                }
                for r in self.items
                if not r["draft"]
            ]
        if "releases?" in endpoint:
            return [self.items]
        if "actions/runs/" in endpoint:
            return self.run
        if endpoint.endswith("/releases"):
            values = dict(a.split("=", 1) for a in args if "=" in a)
            self.assertEqual(values.pop("draft"), "true")
            self.assertEqual(values.pop("prerelease"), "true")
            self.assertEqual(values.pop("make_latest"), "false")
            self.items.append(
                dict(
                    values,
                    id=1,
                    draft=True,
                    prerelease=True,
                    assets=[],
                    html_url="https://example.invalid/release",
                )
            )
        else:
            self.assertTrue(endpoint.endswith("/releases/1"))
            if args:
                self.assertIn("PATCH", args)
                self.assertIn("draft=false", args)
                self.assertIn("make_latest=false", args)
                self.assertIn("prerelease=true", args)
                self.items[0]["draft"] = False
                self.patches += 1
        return self.items[0]

    def gh(self, args, check):
        self.assertEqual(args[:2], ["gh", "release"])
        self.assertEqual(args[3], self.tag)
        self.assertNotIn("--clobber", args)
        if args[2] == "upload":
            self.assertTrue(self.items[0]["draft"])
            for file in args[4 : args.index("--repo")]:
                self.uploads.append(file.name)
                shutil.copyfile(file, self.files / file.name)
                self.items[0]["assets"].append(
                    {
                        "name": file.name,
                        "state": "uploaded",
                        "digest": "sha256:" + build.sha(file),
                        "size": file.stat().st_size,
                    }
                )
                if self.interrupt:
                    raise RuntimeError("模拟中断")
        else:
            self.assertEqual(args[2], "download")
            shutil.copytree(self.files, args[-1], dirs_exist_ok=True)

    def test_partial_upload_resume_and_idempotent_retry(self):
        tag, linux, expected = media.prepare(self.run, self.root, self.out)
        self.remote()
        self.interrupt = True
        with self.assertRaisesRegex(RuntimeError, "模拟中断"):
            publish.publish(tag, linux, self.out, expected)
        self.assertTrue(self.items[0]["draft"])
        self.interrupt = False
        for _ in range(2):
            self.assertFalse(publish.publish(tag, linux, self.out, expected)["draft"])
        self.assertEqual(self.patches, 1)
        self.assertEqual(len(self.uploads), 8)
        self.assertEqual(set(self.uploads), set(expected))

    def test_draft_only_and_conflict(self):
        self.linux["publish_mode"] = self.win["publish_mode"] = "draft"
        self.save()
        tag, linux, expected = media.prepare(self.run, self.root, self.out)
        self.remote()
        self.assertTrue(publish.publish(tag, linux, self.out, expected)["draft"])
        remote = self.files / media.WINDOWS
        remote.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "下载校验"):
            publish.publish(tag, linux, self.out, expected)
        self.items[0]["assets"][0]["digest"] = "sha256:" + "0" * 64
        with self.assertRaises(ValueError):
            publish.publish(tag, linux, self.out, expected)
        self.assertEqual(self.patches, 0)

    def test_full_event_and_recheck_after_media_cleanup(self):
        event = self.root / "event.json"
        build.write(event, {"inputs": self.inputs})
        summary = self.root / "summary.md"
        self.remote()
        original = subprocess.run

        # 保留真实的本地摘要复核，GitHub 的读取与写入都使用内存中的远端替身。
        def api(endpoint, *args):
            if endpoint.endswith("workflows/nightly.yml"):
                return {"id": 15}
            if "actions/runs/" in endpoint:
                return self.run
            return self.api(endpoint, *args)

        downloads = []

        def run(args, **kwargs):
            if args[0] == "sha256sum":
                return subprocess.check_call(args, cwd=kwargs["cwd"])
            if args[:3] == ["gh", "run", "download"]:
                label = args[args.index("--name") + 1]
                dest = args[-1]
                downloads.append(label)
                if label in ("nightly-linux-99-1", "nightly-windows-99-1"):
                    dest.mkdir()
                    file = (
                        "nightly.json"
                        if label == "nightly-linux-99-1"
                        else "windows.json"
                    )
                    shutil.copyfile(self.root / file, dest / file)
                else:
                    self.assertIn(
                        label,
                        ("nightly-media-windows-99-1", "nightly-media-linux-99-1"),
                    )
                    shutil.copytree(self.root / label.split("-")[2], dest)
                return
            return self.gh(args, **kwargs)

        original.side_effect = run
        publish.release.api.side_effect = api
        with patch.dict(
            os.environ,
            GITHUB_EVENT_NAME="workflow_dispatch",
            GITHUB_REPOSITORY=media.REPO,
            GITHUB_REF="refs/heads/main",
            NIGHTLY_PUBLISH_ENABLED="true",
            GITHUB_EVENT_PATH=str(event),
            GITHUB_STEP_SUMMARY=str(summary),
        ):
            build.write(event, {"inputs": dict(self.inputs, mode="draft")})
            with self.assertRaisesRegex(ValueError, "冻结回执"):
                publish.main()
            self.assertEqual(self.items, [])
            build.write(event, {"inputs": self.inputs})
            publish.main()
            publish.main()
        self.assertEqual(downloads.count("nightly-media-windows-99-1"), 1)
        self.assertEqual(downloads.count("nightly-media-linux-99-1"), 1)
        self.assertEqual(self.patches, 1)
        self.assertEqual(summary.read_text().count("预发布已核对下载"), 2)

    def test_source_recheck_and_frozen_approval(self):
        with (
            patch.object(
                publish.release,
                "api",
                side_effect=[{"id": 15}, dict(self.run, run_attempt=2)],
            ),
            self.assertRaisesRegex(ValueError, "重跑"),
        ):
            publish.upstream(self.inputs)
        self.linux["publish_mode"] = self.win["publish_mode"] = "off"
        self.save()
        with self.assertRaisesRegex(ValueError, "未授权"):
            media.verify(self.run, self.root)

    def test_reject_changed_download(self):
        tag, linux, expected = media.prepare(self.run, self.root, self.out)
        self.remote()
        publish.publish(tag, linux, self.out, expected)
        (self.files / media.WINDOWS).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "下载校验"):
            publish.publish(tag, linux, self.out, expected)
        self.assertEqual(self.patches, 1)
