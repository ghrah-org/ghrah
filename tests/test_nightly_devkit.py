# SPDX-License-Identifier: Apache-2.0
"""主线开发引导包必须复用本次冻结的管理工具，不能另行选择版本。"""

import importlib.metadata
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts import build
from scripts import nightly_devkit as kit


class NightlyDevkitTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tools = self.base / "candidate/tools"
        self.tools.mkdir(parents=True)
        sources = {"mei": "1" * 40, "ghrah-toolchain": "2" * 40}
        deps = self.tools / "requirements.txt"
        deps.write_text("example\n")

        def wheel(name, entry):
            file = self.tools / f"{name.replace('-', '_')}-1-py3-none-any.whl"
            with ZipFile(file, "w") as w:
                w.writestr(entry, "")
                w.writestr("tool-1.dist-info/METADATA", "Name: " + name)
            return {
                "wheel": file.name,
                "wheel_sha256": build.sha(file),
                "commit": sources[name],
            }

        self.record = dict(
            wheel("ghrah-toolchain", "ghrah_toolchain/dev_deploy.py"),
            mei=wheel("mei", "mei/entity/revision.py"),
            requirements_sha256=build.sha(deps),
        )
        self.batch = {"commit": "3" * 40, "sources": sources}
        self.freeze()

    def freeze(self):
        build.write(self.tools / "toolchain.json", self.record)
        manifest = self.tools.parent / "candidate.json"
        build.write(
            manifest,
            {
                "distribution": {"commit": self.batch["commit"], "dirty": False},
                "sources": self.batch["sources"],
                "files": {
                    f"tools/{p.name}": {
                        "sha256": build.sha(p),
                        "size": p.stat().st_size,
                    }
                    for p in self.tools.iterdir()
                },
            },
        )
        self.batch["verified"] = {"candidate_sha256": build.sha(manifest)}

    def archive(self, change=None):
        dest = self.base / "devkit"
        dest.mkdir(exist_ok=True)
        file = dest / kit.NAME
        with ZipFile(file, "w") as z:
            for src in kit.inputs(self.base, self.batch):
                z.writestr(
                    f"payload/{src.name}",
                    b"other" if src.name == change else src.read_bytes(),
                )
        (dest / "SHA256SUMS").write_bytes(f"{build.sha(file)}  {file.name}\n".encode())

    def test_uses_exact_candidate_and_rechecks_inner_bytes(self):
        self.archive()
        info = kit.receipt(self.base, self.batch)
        self.assertEqual(
            info["inputs"]["requirements.txt"], self.record["requirements_sha256"]
        )
        self.assertEqual(info["sha256"], build.sha(self.base / "devkit" / kit.NAME))
        self.archive(self.record["mei"]["wheel"])
        with self.assertRaisesRegex(ValueError, "本批输入不符"):
            kit.receipt(self.base, self.batch)

    def test_create_reuses_wheels_and_produces_repeatable_archive(self):
        try:
            version = importlib.metadata.version("platformdirs")
        except importlib.metadata.PackageNotFoundError:
            self.skipTest("需要本批管理工具环境")
        if version != "4.14.5":
            self.skipTest("需要锁定的 platformdirs")
        with patch.object(
            kit.subprocess,
            "check_output",
            side_effect=["--from-github", "--dry-run", "--development-revision"] * 2,
        ):
            kit.create(self.base, self.batch)
            first = kit.receipt(self.base, self.batch)
            (self.base / "devkit").rename(self.base / "first")
            kit.create(self.base, self.batch)
            self.assertEqual(first, kit.receipt(self.base, self.batch))
        with ZipFile(self.base / "devkit" / kit.NAME) as z:
            self.assertIn("payload/builder/scripts/repo_create.py", z.namelist())
            self.assertIn("payload/builder/scripts/repo_derive.py", z.namelist())
            self.assertNotIn("payload/builder/scripts/nightly_publish.py", z.namelist())
            self.assertTrue(any(n.endswith("/LICENSE") for n in z.namelist()))

    def test_author_wheel_is_required_and_bound_to_core(self):
        chain = self.tools / self.record["wheel"]
        with ZipFile(chain, "w") as w:
            w.writestr(
                "tool-1.dist-info/METADATA", "Requires-Dist: ghrah-ability-format==1"
            )
        self.record["wheel_sha256"] = build.sha(chain)
        self.freeze()
        with self.assertRaisesRegex(ValueError, "作者规则"):
            kit.inputs(self.base, self.batch)
        author = self.tools / "ghrah_ability_format-1-py3-none-any.whl"
        with ZipFile(author, "w") as w:
            w.writestr("ghrah_ability_format/authoring.py", b"")
        self.batch["sources"]["ghrah-core"] = "4" * 40
        entry = self.record["ability_format"] = {
            "commit": "4" * 40,
            "wheel": author.name,
            "version": "1",
            "wheel_sha256": build.sha(author),
            "source_files": {"authoring.py": kit.hashlib.sha256(b"").hexdigest()},
        }
        self.freeze()
        self.archive()
        self.assertEqual(
            kit.receipt(self.base, self.batch)["inputs"][author.name], build.sha(author)
        )
        for key, value in (
            ("commit", "5" * 40),
            ("version", "2"),
            ("wheel_sha256", "bad"),
            ("source_files", {}),
        ):
            with self.subTest(key=key):
                original = entry[key]
                entry[key] = value
                self.freeze()
                with self.assertRaisesRegex(ValueError, "作者规则"):
                    kit.inputs(self.base, self.batch)
                entry[key] = original

    def test_mismatched_checkout_and_tool_commits_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "选源"):
            kit.inputs(self.base, dict(self.batch, commit="4" * 40))
        self.record["mei"]["commit"] = "4" * 40
        self.freeze()
        with self.assertRaisesRegex(ValueError, "工具来源"):
            kit.inputs(self.base, self.batch)

    def test_changed_requirements_or_receipt_are_rejected(self):
        (self.tools / "requirements.txt").write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "候选工具"):
            kit.inputs(self.base, self.batch)
        (self.tools.parent / "candidate.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "候选回执"):
            kit.inputs(self.base, self.batch)

    def test_old_commands_cannot_produce_a_broken_kit(self):
        with (
            patch.object(kit.subprocess, "check_output", return_value="old"),
            self.assertRaisesRegex(ValueError, "缺少开发命令"),
        ):
            kit.create(self.base, self.batch)
        self.assertFalse((self.base / "devkit").exists())

    def test_rejects_changed_archive_and_extra_wheel(self):
        self.archive()
        with ZipFile(self.base / "devkit" / kit.NAME, "a") as z:
            z.writestr("payload/other.whl", b"extra")
        with self.assertRaisesRegex(ValueError, "校验清单"):
            kit.receipt(self.base, self.batch)
        kitdir = self.base / "devkit"
        (kitdir / "SHA256SUMS").write_bytes(
            f"{build.sha(kitdir / kit.NAME)}  {kit.NAME}\n".encode()
        )
        with self.assertRaisesRegex(ValueError, "集合不符"):
            kit.receipt(self.base, self.batch)
