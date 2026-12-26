"""离线检查日期标签、交付文件和发布条件。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = json.loads(
            (release.ROOT / ".github/release/2026.12.26.json").read_bytes()
        )
        sources = {}
        for name, item in self.data["assets"].items():
            file = self.root / name
            file.write_bytes(name.encode())
            item.update(size=file.stat().st_size, sha256=release.checksum(file))
            sources[name] = file
        out = self.root / "out"
        release.prepare(self.data, sources, out)
        self.sources = sources
        self.files = {i: p.read_bytes() for i, p in enumerate(sorted(out.iterdir()))}
        self.assets = [
            {
                "name": file.name,
                "id": i,
                "state": "uploaded",
                "digest": "sha256:" + hashlib.sha256(self.files[i]).hexdigest(),
            }
            for i, file in enumerate(sorted(out.iterdir()))
        ]
        self.commit = "a" * 40
        self.draft = {
            "tag_name": self.data["tag"],
            "draft": True,
            "id": 5,
            "target_commitish": self.commit,
            "assets": self.assets,
        }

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

    def test_changed_installer(self):
        self.sources[release.LINUX].write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "已验收"):
            release.prepare(self.data, self.sources, self.root / "other")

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
                release.publish(self.data, self.commit)
            self.assertEqual(api.call_count, 2)

    def download(self, command, stdout, check):
        self.assertTrue(check)
        stdout.write(self.files[int(command[2].split("/")[-1])])

    def test_corrupt_download_blocks_publish(self):
        self.files[0] = b"changed"
        with (
            patch.object(
                release, "api", side_effect=[{"sha": self.commit}, [[self.draft]]]
            ) as api,
            patch.object(release.subprocess, "run", self.download),
            self.assertRaisesRegex(ValueError, "下载"),
        ):
            release.publish(self.data, self.commit)
        self.assertEqual(api.call_count, 2)

    def test_publish_only_after_recheck(self):
        inputs = self.draft | {
            "assets": [a for a in self.assets if a["name"] in self.sources]
        }
        uploads = {}

        def invoke(command, check, stdout=None):
            if command[1] == "api":
                self.download(command, stdout, check)
            else:
                self.assertEqual(
                    command[:4], ["gh", "release", "upload", self.data["tag"]]
                )
                uploads.update({path.name: path.read_bytes() for path in command[4:-2]})

        result = self.draft | {"draft": False, "prerelease": True, "html_url": "test"}
        with (
            patch.object(
                release,
                "api",
                side_effect=[
                    {"sha": self.commit},
                    [[inputs]],
                    self.draft,
                    {"sha": self.commit},
                    result,
                ],
            ) as api,
            patch.object(release.subprocess, "run", invoke),
            patch("builtins.print"),
        ):
            release.publish(self.data, self.commit)
        self.assertEqual(api.call_count, 5)
        self.assertEqual(uploads, release.metadata(self.data))
        self.assertIn("PATCH", api.call_args.args)
        self.assertIn("prerelease=true", api.call_args.args)
