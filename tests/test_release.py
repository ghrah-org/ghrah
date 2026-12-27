"""离线检查日期标签、交付文件和发布条件。"""

import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.commit = "a" * 40
        self.out = self.root / "out"
        latest = max((release.ROOT / ".github/release").glob("????.??.??.json"))
        self.manifest = data = release.manifest(latest.stem)
        lock = tomllib.loads((release.ROOT / "locks/linux-x86_64.toml").read_text())
        for system, (name, platform, runtime) in release.PLATFORMS.items():
            folder = self.root / system
            folder.mkdir()
            for name in release.filenames(data, system):
                file = folder / name
                file.write_bytes(name.encode())
                (folder / (name + ".sha256")).write_text(
                    f"{release.checksum(file)}  {name}\n"
                )
            host = folder / ("portable/host.json" if system == "linux" else "host.json")
            host.parent.mkdir(exist_ok=True)
            host.write_text(
                json.dumps(
                    {
                        "host": "ghrah-observer-tauri",
                        "dirty": False,
                        "version": data["version"],
                        "platform": platform,
                        "source_commit": data["sources"]["ghrah-monorepo"],
                    }
                )
            )
            if not runtime:
                continue
            base = folder / runtime
            (base / "release").mkdir(parents=True)
            (base / "toolchain.json").write_text(
                json.dumps(
                    {
                        "commit": data["sources"]["ghrah-toolchain"],
                        "wheel_sha256": lock["tools"]["toolchain_sha256"],
                        "mei": {
                            "commit": data["sources"]["mei"],
                            "wheel_sha256": lock["tools"]["mei_sha256"],
                        },
                    }
                )
            )
            profile = {
                "id": "ghrah",
                "version": data["version"],
                "revision": data["revision"],
                "target": platform,
                "sha256": "b" * 64,
            }
            members = [
                {"id": k, "version": v, "revision": r}
                for k, (v, r) in data["members"].items()
            ]
            (base / "release/runtime-plan.json").write_text(
                json.dumps(
                    {"assembly": {"profile": profile, "lock": {"members": members}}}
                )
            )
        self.data = release.prepare(data, self.root, self.out, self.commit)
        self.assets = [
            {
                "name": file.name,
                "state": "uploaded",
                "digest": "sha256:" + release.checksum(file),
            }
            for file in self.out.iterdir()
        ]
        self.draft = {
            "tag_name": self.data["tag"],
            "draft": True,
            "id": 5,
            "target_commitish": self.commit,
            "assets": self.assets,
        }

    def test_linux_formats_and_historical_release(self):
        legacy = release.manifest("2026.12.26")
        self.assertEqual(release.filenames(legacy, "linux"), ("ghrah-desktop.run",))
        self.assertEqual(len(self.data["assets"]), 5)
        folder = self.root / "linux"
        old = folder / "ghrah-desktop.run"
        old.touch()
        with self.assertRaisesRegex(ValueError, "包集合"):
            release.prepare(self.manifest, self.root, self.root / "extra", self.commit)
        old.unlink()
        next(folder.glob("*.rpm")).unlink()
        with self.assertRaisesRegex(ValueError, "包集合"):
            release.prepare(
                self.manifest, self.root, self.root / "missing", self.commit
            )

    def test_calendar_date_required(self):
        for tag in (
            "v2026.12.26",
            "2026.2.26",
            "2026.02.29",
            "2026.13.01",
            "../2026.12.26",
        ):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                release.manifest(tag)

    def test_changed_installer_or_commit(self):
        with self.assertRaises(ValueError):
            release.verify(self.manifest, self.out, "c" * 40)
        (self.out / release.WINDOWS).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "摘要"):
            release.verify(self.manifest, self.out, self.commit)

    def test_reject_different_members_or_checksum(self):
        with self.assertRaisesRegex(ValueError, "运行组件"):
            release.prepare(
                self.manifest | {"members": {}},
                self.root,
                self.root / "bad",
                self.commit,
            )
        (self.root / "macos" / release.MAC).write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "摘要"):
            release.prepare(self.manifest, self.root, self.root / "bad", self.commit)

    def test_reject_missing_extra_or_changed_asset(self):
        for assets in (
            self.assets[1:],
            self.assets + self.assets[:1],
            self.assets[1:] + [self.assets[0] | {"digest": "wrong"}],
        ):
            with self.assertRaises(ValueError):
                release.check_assets(self.data, assets)

    def test_reject_published_or_wrong_target(self):
        for change in ({"draft": False}, {"target_commitish": "b" * 40}):
            with (
                patch.object(
                    release,
                    "api",
                    side_effect=[{"sha": self.commit}, [[self.draft | change]]],
                ) as api,
                self.assertRaises(ValueError),
            ):
                release.publish(self.data, self.commit, self.out)
            self.assertEqual(api.call_count, 2)

    def test_reject_changed_tag_before_publish(self):
        ref = {"sha": self.commit}
        with (
            patch.object(
                release,
                "api",
                side_effect=[ref, [[self.draft]], self.draft, {"sha": "c" * 40}],
            ) as api,
            self.assertRaisesRegex(ValueError, "标签已改变"),
        ):
            release.publish(self.data, self.commit, self.out)
        self.assertEqual(api.call_count, 4)

    def test_publish_only_after_recheck(self):
        result = self.draft | {"draft": False, "prerelease": True, "html_url": "test"}
        ref = {"sha": self.commit}
        for new in (True, False):
            draft = self.draft | {"assets": [] if new else self.assets[:2]}
            calls = [ref, [], draft] if new else [ref, [[draft]]]
            with (
                patch.object(
                    release, "api", side_effect=calls + [self.draft, ref, result]
                ) as api,
                patch.object(release.subprocess, "run") as upload,
                patch("builtins.print"),
            ):
                release.publish(self.data, self.commit, self.out)
            command = upload.call_args.args[0]
            self.assertEqual(command[:4], ["gh", "release", "upload", self.data["tag"]])
            self.assertEqual(
                {p.name for p in command[4:-2]},
                {a["name"] for a in self.assets if a not in draft["assets"]},
            )
            self.assertIn("PATCH", api.call_args.args)
            self.assertIn("prerelease=true", api.call_args.args)
