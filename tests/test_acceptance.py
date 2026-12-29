# SPDX-License-Identifier: Apache-2.0
"""发行验收拒绝用例，测试只使用本地小样本。"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from scripts import verify_applications as apps
from scripts import verify_package_releases as gate
from scripts import verify_release_upgrade as upgrade


class ProvenanceTests(unittest.TestCase):
    def test_development_identity_and_dependency_bound(self):
        pin = {
            "id": "web",
            "version": "1.0.0",
            "revision": 5,
            "target": "linux-x86_64",
            "sha256": "a" * 64,
        }
        dev = dict(pin, development_revision=2, sha256="b" * 64)
        later = dict(pin, revision=6, sha256="c" * 64)
        identities = {}
        gate.remember(identities, [pin, dev, later])
        self.assertEqual(len(identities), 3)
        with self.assertRaisesRegex(ValueError, "同身份"):
            gate.remember(identities, [dict(dev, sha256="d" * 64)])
        rule = {
            "id": "web",
            "version": "=1.0.0",
            "revision": 5,
            "development_revision": 2,
        }
        row = {"conflicts": [], "requires": [rule]}
        for item in (dev, dict(dev, development_revision=10), later):
            gate.dependencies(row, {"web": item})
        for item in (pin, dict(dev, development_revision=1)):
            with self.assertRaisesRegex(ValueError, "依赖不满足"):
                gate.dependencies(row, {"web": item})
        for bad in (True, 0, None, 2147483648):
            with self.assertRaises(ValueError):
                gate.revision_key(dict(dev, development_revision=bad))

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


class ApplicationTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.commit = "a" * 40
        self.original = self.root / "original"
        self.original.mkdir()
        self.folder = self.root / "agentconf"
        self.folder.mkdir()
        self.package = self.folder / "service.ghpkg"
        self.package.write_bytes(b"abc")
        self.digest = gate.release.checksum(self.package)
        self.path = self.folder / (apps.SERVICE + ".build.json")
        self.doc = {
            "kind": "recipe-build",
            "schema": 1,
            "target": apps.TARGET,
            "offline": True,
            "source_mode": "commit",
            "sources": {k: {"commit": self.commit} for k in ("main", "recipe")},
            "tools": {
                "python3.15": {
                    "path": str(self.root / "old/python"),
                    "sha256": "b" * 64,
                }
            },
            "archives": {
                apps.SERVICE: {
                    "file": self.package.name,
                    "size": 3,
                    "sha256": self.digest,
                }
            },
        }
        self.pin()

    def pin(self):
        previous = self.original / self.path.name
        previous.write_text(json.dumps(self.doc))
        summary = self.original / (self.commit + ".json")
        summary.write_text(
            json.dumps(
                {
                    "source": self.commit,
                    "files": {self.path.name: gate.release.checksum(previous)},
                }
            )
        )
        self.entry = {
            "receipt": gate.release.checksum(summary),
            "packages": {apps.SERVICE: self.digest},
        }

    def evaluate(self):
        self.path.write_text(json.dumps(self.doc))
        return apps.check_build(self.root, apps.SERVICE, self.commit, self.entry)

    def test_only_interpreter_path_may_differ(self):
        python = self.doc["tools"]["python3.15"]
        python["path"] = str(self.root / "python")
        self.assertEqual(self.evaluate()["sha256"], self.digest)
        python["sha256"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "解释器路径外"):
            self.evaluate()

    def test_pinned_receipt_cannot_replace_package_or_mix_commits(self):
        self.package.write_bytes(b"xyz")
        with self.assertRaisesRegex(ValueError, "复建"):
            self.evaluate()
        self.package.write_bytes(b"abc")
        self.doc["sources"]["recipe"]["commit"] = "d" * 40
        self.pin()
        with self.assertRaisesRegex(ValueError, "来源"):
            self.evaluate()


class PackageTests(unittest.TestCase):
    def test_legacy_minimum_can_be_absent_but_not_invalid(self):
        dep = {"id": "kernel", "version": "=1"}
        row = {"requires": [dep], "conflicts": []}
        locked = {"kernel": {"version": "1", "revision": 2}}
        gate.dependencies(row, locked)
        for value in (None, 0, True, 3, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "依赖"):
                dep["revision"] = value
                gate.dependencies(row, locked)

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
        with self.assertRaisesRegex(ValueError, "成员变化"):
            gate.transition(old, new, apps.WEB)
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
