# SPDX-License-Identifier: Apache-2.0
"""用临时副本验证 Windows 原生源的并发、错误输入与恢复。"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.build import ROOT, sha

try:
    from ghrah_toolchain import dev_init
    from ghrah_toolchain.commands import repo
    from mei.errors import MeiError

    from scripts import local_source
except ModuleNotFoundError as exc:
    if exc.name not in ("ghrah_toolchain", "mei") or os.getenv("GHRAH_WINDOWS_SOURCE"):
        raise

SOURCE = os.getenv("GHRAH_WINDOWS_SOURCE")


def publish(root, receipt, old, base, stop=False):
    if stop:
        # 在已经落下本代历史、尚未切换活动指针时强制退出。
        local_source.activate = lambda *_: os._exit(77)
    args = SimpleNamespace(
        action="derive",
        source=root,
        revision=None,
        development_revision=2,
        base=base,
        replace=[(receipt, sha(receipt))],
    )
    try:
        local_source.publish(args, expected_index=old)
    except ValueError as exc:
        if "软件源已变化" not in str(exc):
            raise
        return 2
    return 0


@unittest.skipUnless(SOURCE and sys.platform == "win32", "需要 Windows 实机原生目录源")
class NativeSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.root = self.work / "目录 源"
        shutil.copytree(SOURCE, self.root)
        self.report = json.loads((self.root / "build-report.json").read_bytes())
        self.old = self.report["index_sha256"]
        self.base = self.report["profile_sha256"]
        self.receipt = self.work / "part/build.json"

    def cli(self, *args):
        return subprocess.check_output(
            [sys.executable, "-B", *args], cwd=ROOT, timeout=120
        )

    def check(self, original):
        record = json.loads(
            self.cli("-m", "scripts.native_source", "replay", "--source", self.root)
        )
        self.assertEqual(record["index_sha256"] == self.old, original)
        if original:
            self.assertEqual(
                record["plan_sha256"], self.report["verified"]["plan_sha256"]
            )
        else:
            self.assertEqual(len(local_source.describe(self.root)["history"]), 2)

    def prepare(self):
        project = self.work / "web"
        (project / "ghrah").mkdir(parents=True)
        (project / "connections.js").write_text("/* dev.2 */")
        (project / "ghrah/recipe.toml").write_text("""kind="packaging"
schema=3
targets=["windows-x86_64"]
[sources.main]
kind="local"
path="."
include=["connections.js"]
[[stage]]
from="main/connections.js"
to="web/agentconf/connections.js"
[packages.agentconf-settings-web]
version="0.3.0-alpha.0"
revision=5
summary="test"
license="Apache-2.0"
maintainers=["test"]
files=[{path="web/agentconf/",export="agentconf",format="web-assets",members=["connections.js"]}]
""")
        self.cli(
            "-IB",
            "-m",
            "mei",
            "recipe",
            "build",
            project,
            "--development",
            "--development-revision",
            "2",
            "--out",
            self.receipt.parent,
        )

    def spawn(self, mode="write"):
        p = subprocess.Popen(
            [
                sys.executable,
                "-B",
                __file__,
                mode,
                self.root,
                self.receipt,
                self.old,
                self.base,
            ],
            cwd=ROOT,
        )
        self.addCleanup(p.wait, timeout=100)
        return p

    def test_two_writers(self):
        self.prepare()
        children = [self.spawn(), self.spawn()]
        self.assertEqual(sorted(p.wait(timeout=120) for p in children), [0, 2])
        self.check(False)

    def test_abandoned_commit(self):
        self.prepare()
        self.assertEqual(self.spawn("stop").wait(timeout=100), 77)
        self.check(True)
        self.assertEqual(self.spawn().wait(timeout=100), 0)
        self.check(False)

    def test_busy_readonly_index(self):
        self.prepare()
        pointer = self.root / "index.json"
        with pointer.open("rb"), self.assertRaises(PermissionError):
            publish(self.root, self.receipt, self.old, self.base)
        self.assertFalse(pointer.stat().st_mode & 0o200)
        self.check(True)
        self.assertEqual(self.spawn().wait(timeout=100), 0)
        self.check(False)

    def test_hardlink(self):
        self.prepare()
        alias = self.work / "alias"
        os.link(self.root / "index.json", alias)
        with self.assertRaisesRegex(ValueError, "硬链接"):
            publish(self.root, self.receipt, self.old, self.base)
        self.assertEqual(sha(alias), self.old)
        self.check(True)

    def test_bad_target_or_digest_and_missing_archive(self):
        marker = self.root / local_source.MARK
        marker.chmod(0o600)
        marker.write_bytes(b"ghrah-local-source/1 linux-x86_64-gnu unstable\n")
        with self.assertRaises(ValueError):
            local_source.snapshot(self.root)
        marker.write_bytes(local_source.FORMAT)
        member = next((self.root / "pool").glob("*.ghpkg"))
        member.chmod(0o600)
        member.write_bytes(b"broken")
        with self.assertRaises((MeiError, ValueError, OSError)):
            local_source.snapshot(self.root)
        member.unlink()
        with self.assertRaises((MeiError, ValueError, OSError)):
            local_source.snapshot(self.root)

    def test_report_must_bind_inputs_and_admin(self):
        from ghrah_toolchain.errors import ToolchainError

        root = self.root
        for relative in ("source.json", "build-report.json", "admin/index.json"):
            file = root / relative
            file.chmod(0o600)
            raw = file.read_bytes()
            if relative == "build-report.json":
                changed = dict(self.report, target="linux-x86_64-gnu")
                file.write_text(json.dumps(changed))
            else:
                file.write_bytes(raw + b" ")
            with (
                self.subTest(relative=relative),
                self.assertRaises((ToolchainError, MeiError, ValueError)),
            ):
                repo._verify(root, "ghrah-org/ghrah", "windows-x86_64", [])
            file.write_bytes(raw)

    def test_claim_empty_directory_only(self):
        root = self.work / "empty"
        with local_source.writer(root):
            self.assertEqual(
                (root / local_source.MARK).read_bytes(), local_source.FORMAT
            )
        unmanaged = self.work / "occupied"
        unmanaged.mkdir()
        (unmanaged / "keep").touch()
        with (
            self.assertRaisesRegex(ValueError, "已有目录"),
            local_source.writer(unmanaged),
        ):
            self.fail()
        self.assertEqual(list(unmanaged.iterdir()), [unmanaged / "keep"])

    def test_registration_and_import(self):
        repo._verify(self.root, "ghrah-org/ghrah", "windows-x86_64", [])
        dest = self.work / "imported"
        dev_init._import_source(
            SimpleNamespace(project_source=dest, target="windows-x86_64"),
            self.root,
            self.old,
        )
        self.root = dest
        self.check(True)


if __name__ == "__main__":
    raise SystemExit(
        publish(
            Path(sys.argv[2]),
            Path(sys.argv[3]),
            sys.argv[4],
            sys.argv[5],
            sys.argv[1] == "stop",
        )
    )
