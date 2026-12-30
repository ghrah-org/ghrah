# SPDX-License-Identifier: Apache-2.0
"""复核默认助手的 Skill、目录选择授权与历史组合重放。"""

import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import nightly, split_build

IMPORTS = {"import_begin", "import_append", "import_finish", "import_abort"}


PERSONAL = {
    "personal_chat_send",
    "project_agent_ability_list",
    "project_agent_ability_update_members",
}


class PersonalSkillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.layout = self.work / "selection/packages.toml"
        self.layout.parent.mkdir()
        self.original = split_build.LAYOUT.read_bytes()
        self.layout.write_bytes(self.original)
        self.config = nightly.selection()["policy"]

    def service(self, package, service, scheme, actions):
        dest = self.work / "parts" / package / "packages" / package / "data/services"
        dest.mkdir(parents=True, exist_ok=True)
        (dest / f"{service}.toml").write_text(
            f'id = "{service}"\n[schemes.{scheme}]\nactions = {sorted(actions)!r}\n'
        )

    def test_main_allows_versioned_shell_and_complete_agent_icons(self):
        with patch.dict(os.environ, NIGHTLY_MODE="main"):
            policy = nightly.selection()["policy"]
        workspace = tomllib.loads(self.original.decode())["resources"]["workspace-abilities"]
        self.assertIn("shell/ability.yaml", workspace["members"])
        self.assertNotIn("shell/0.2.0/ability.yaml", workspace["members"])
        self.assertCountEqual(
            policy["optional_workspace_members"],
            ["fs/0.4.0/ability.yaml", "shell/0.2.0/ability.yaml"],
        )
        self.assertCountEqual(
            policy["subject_icons"],
            ["icons/manifest.json", "icons/project.svg", "icons/room.svg", "icons/Fluent-MIT.txt"],
        )
        with patch.dict(os.environ, NIGHTLY_MODE="r31", GITHUB_EVENT_NAME="local"):
            baseline = nightly.selection()["policy"]
        self.assertNotIn("optional_workspace_members", baseline)
        self.assertNotIn("subject_icons", baseline)

    def test_r31_and_pre_chat_layout_are_unchanged(self):
        with patch.dict(os.environ, NIGHTLY_MODE="r31", GITHUB_EVENT_NAME="local"):
            split_build.grant_personal_skill(self.work, nightly.selection()["policy"])
        self.assertEqual(self.layout.read_bytes(), self.original)
        self.service("ghrah-subject", "subject", "project", ["room_chat_read"])
        split_build.grant_personal_skill(self.work, self.config)
        self.assertEqual(self.layout.read_bytes(), self.original)

    def test_files_do_not_authorize_skill_import(self):
        for action in PERSONAL:
            with self.subTest(action=action):
                self.service(
                    "ghrah-subject", "subject", "project",
                    (PERSONAL - {action}) | {"personal_chat_files"},
                )
                split_build.grant_personal_skill(self.work, self.config)
                self.assertEqual(self.layout.read_bytes(), self.original)

    def test_require_complete_import_and_limit_it_to_subject(self):
        self.service("ghrah-subject", "subject", "project", PERSONAL)
        self.service("ghrah-core", "core-abilities", "ability", IMPORTS - {"import_abort"})
        with self.assertRaisesRegex(ValueError, "完整 Skill"):
            split_build.grant_personal_skill(self.work, self.config)
        self.assertEqual(self.layout.read_bytes(), self.original)
        self.service("ghrah-core", "core-abilities", "ability", IMPORTS | {"ability_grant"})
        for _ in range(2):
            split_build.grant_personal_skill(self.work, self.config)
        layout = tomllib.loads(self.layout.read_text())
        grant = layout["access"].pop()
        self.assertEqual((grant["subject"], grant["resource"]), ("subject", "core-abilities"))
        self.assertCountEqual(grant["actions"], IMPORTS)
        self.assertEqual(layout, tomllib.loads(self.original.decode()))

    def test_directory_picker_requires_current_policy_and_workspace_actions(self):
        with patch.dict(os.environ, NIGHTLY_MODE="r31", GITHUB_EVENT_NAME="local"):
            split_build.grant_directory_picker(self.work, nightly.selection()["policy"])
        for action in (
            "room_chat_read",
            "personal_chat_switch",
            "personal_chat_workspaces",
        ):
            self.service("ghrah-subject", "subject", "project", [action])
            split_build.grant_directory_picker(self.work, self.config)
            self.assertEqual(self.layout.read_bytes(), self.original)

    def test_directory_picker_is_limited_to_subject_and_preserves_skill_grant(self):
        self.service(
            "ghrah-subject",
            "subject",
            "project",
            [
                *PERSONAL,
                "personal_chat_files",
                "personal_chat_switch",
                "personal_chat_workspaces",
            ],
        )
        self.service("ghrah-core", "core-abilities", "ability", IMPORTS)
        split_build.grant_personal_skill(self.work, self.config)
        expected = tomllib.loads(self.layout.read_text())
        self.assertCountEqual(expected["access"][-1]["actions"], IMPORTS)
        expected["settings"]["observer"]["desktop_directory_pickers"] = ["subject"]
        split_build.grant_directory_picker(self.work, self.config)
        self.assertEqual(tomllib.loads(self.layout.read_text()), expected)
        applied = self.layout.read_bytes()
        split_build.grant_directory_picker(self.work, self.config)
        self.assertEqual(self.layout.read_bytes(), applied)

    def test_directory_picker_does_not_overwrite_explicit_policy(self):
        self.service(
            "ghrah-subject",
            "subject",
            "project",
            [
                "personal_chat_switch",
                "personal_chat_workspaces",
            ],
        )
        original = self.original.replace(
            b"[settings.observer]",
            b"[settings.observer]\ndesktop_directory_pickers = []",
        )
        self.layout.write_bytes(original)
        with self.assertRaisesRegex(ValueError, "目录选择声明"):
            split_build.grant_directory_picker(self.work, self.config)
        self.assertEqual(self.layout.read_bytes(), original)
