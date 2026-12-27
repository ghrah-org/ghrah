# SPDX-License-Identifier: Apache-2.0
"""发行验收拒绝用例，测试只使用本地小样本。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts import verify_package_releases as gate
from scripts import verify_release_upgrade as upgrade


class ProvenanceTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.folder = Path(scratch.name)
        self.media = {"tag": "2026.12.26", "commit": "b" * 40}
        self.expected = {}
        self.runs = {}
        for key, job in enumerate(
            ("distribution-release", "package-release", "publish"), 1
        ):
            repo = "ghrah-org/ghrah-monorepo" if key == 1 else "ghrah-org/ghrah"
            commit = "a" * 40 if key == 1 else self.media["commit"]
            self.expected[str(key)] = {"workflow": job, "commit": commit, "attempt": 2}
            self.runs[str(key)] = {
                "repository": {"full_name": repo},
                "head_repository": {"full_name": repo},
                "html_url": f"https://github.com/{repo}/actions/runs/{key}",
                "path": f".github/workflows/{job}.yml",
                "head_sha": commit,
                "id": key,
                "run_attempt": 2,
                "status": "completed",
                "conclusion": "success",
                "head_branch": self.media["tag"],
            }

    def evaluate(self):
        for key, record in self.runs.items():
            raw = json.dumps(record).encode()
            (self.folder / (key + ".json")).write_bytes(raw)
            self.expected[key]["sha256"] = hashlib.sha256(raw).hexdigest()
        return gate.runs(self.folder, self.expected, self.media)

    def test_incomplete_candidate_lock(self):
        with self.assertRaisesRegex(ValueError, "候选锁缺项"):
            gate.check_candidate(self.folder, {"files": {}, "plans": {}}, {})

    def test_three_distinct_runs(self):
        self.assertEqual(len(self.evaluate()), 3)

    def test_wrong_repository_old_attempt_and_reused_identity(self):
        original = self.runs["2"]
        for key, value in (
            ("repository", self.runs["1"]["repository"]),
            ("id", 1),
            ("run_attempt", 1),
            ("head_sha", "c" * 40),
            ("path", self.runs["1"]["path"]),
            ("conclusion", "failure"),
        ):
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.runs["2"] = {**original, key: value}
                self.evaluate()

    def test_legacy_record_required(self):
        del self.expected["1"], self.runs["1"]
        with self.assertRaises(ValueError):
            self.evaluate()

    def test_no_duplicate_json_keys_or_unpinned_content(self):
        path = self.folder / "test.json"
        path.write_bytes(b'{"id":1,"id":2}')
        with self.assertRaises(ValueError):
            gate.read(path)
        with self.assertRaises(ValueError):
            gate.read(path, "0" * 64)

    def test_archive_and_launch_pins(self):
        path = self.folder / "artifacts.json"
        path.write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "未授权"):
            upgrade.verify_launcher(self.folder, "0" * 64)
        (self.folder / "SHA256SUMS").write_text("0" * 64 + "  artifacts.json\n")
        with self.assertRaisesRegex(ValueError, "损坏"):
            gate.legacy(self.folder, upgrade.digest(self.folder / "SHA256SUMS"))


class PackageTests(unittest.TestCase):
    def test_identity_and_path_ownership(self):
        with self.assertRaises(ValueError):
            gate.unique([("editor", 1), ("editor", 2)])
        for path in ("web/a", "WEB/A", "../x", "/x", "C:/x", "a\\b"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                gate.ownership(
                    {
                        "a": {"files": [{"path": "web/a"}]},
                        "b": {"files": [{"path": path}]},
                    }
                )

    def test_untrusted_action_or_unsatisfied_dependency(self):
        dep = {"id": "core", "version": "=1", "revision": 3}
        spec = {"requires": [dep], "conflicts": []}
        actual = {"version": "1", "revision": 3}
        gate.dependencies(spec, {"core": actual})
        for invalid in (
            {},
            {"core": {**actual, "version": "2"}},
            {"core": {**actual, "revision": 2}},
        ):
            with self.assertRaisesRegex(ValueError, "依赖"):
                gate.dependencies(spec, invalid)
        with self.assertRaisesRegex(ValueError, "维护动作"):
            gate.dependencies({**spec, "hooks": {"install": "extra"}}, {"core": actual})

    def test_unknown_target_and_source(self):
        with self.assertRaisesRegex(ValueError, "目标"):
            gate.inspect(Path("."), "other", None)
        with self.assertRaisesRegex(ValueError, "来源"):
            gate.sources(Path("."), {"untracked": {}})

    def test_single_component_upgrade(self):
        original = {"version": "1", "revision": 1, "sha256": "a", "size": 9}
        updated = {**original, "revision": 2, "sha256": "b"}
        old = dict.fromkeys(("ghrah", "text-editor", "observer"), original)
        new = {**old, "ghrah": updated, "text-editor": updated}
        self.assertEqual(gate.transition(old, new), 18)
        for invalid in (
            {**new, "observer": updated},
            {**new, "ghrah": original},
            {**new, "text-editor": {**updated, "revision": 1}},
        ):
            with self.assertRaises(ValueError):
                gate.transition(old, invalid)

    def test_same_identity_cannot_change_bytes(self):
        entry = {
            "id": "ghrah-core",
            "version": "1",
            "revision": 4,
            "sha256": "abc",
            "target": "linux-x86_64",
        }
        identities = {}
        gate.remember(
            identities,
            [entry, entry, {**entry, "target": "windows-x86_64", "sha256": "def"}],
        )
        with self.assertRaisesRegex(ValueError, "同身份不同字节"):
            gate.remember(identities, [{**entry, "sha256": "def"}])
