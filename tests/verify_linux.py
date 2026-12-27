# SPDX-License-Identifier: Apache-2.0
"""从系统包的程序目录验证冷启动、重开与停机。"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def verify(root, tmp_path):
    assert (root / "system-package").read_text() == "ghrah-desktop\n"
    assert not (root / "webkit").exists()
    assert not (root / "register.py").exists()
    data = tmp_path / "user data"
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.check_output(args, env=env, cwd=tmp_path, timeout=210)

    run(root / "ghrah-desktop", "--install")
    base = data / "ghrah-observer-desktop"
    launcher = root / "ghrah-desktop"
    current = base / "state/instances/desktop/current"
    original = current.lstat()
    assert (current / "env/.venv/bin/python").resolve().is_relative_to(root / "python")
    assert json.loads(run(launcher, "--status"))["data"]["state"] == "stopped"
    assert not (data / "applications/org.ghrah.observer.desktop.desktop").exists()

    def connect():
        return json.loads(
            run(root / "bin/python", "-I", "-B", root / "runtime.py", "open")
        )["data"]

    try:
        first = connect()
        assert first["state"] == "running"
        url = first["addresses"]["observer"] + "/desktop"
        with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
            assert response.status == 200 and response.url == url
        run(root / "ghrah-desktop", "--install")
        second = connect()
        assert first["pid"] == second["pid"]
        assert first["generation"] == second["generation"]
        assert current.lstat().st_ino == original.st_ino
        assert current.lstat().st_mtime_ns == original.st_mtime_ns
    finally:
        assert json.loads(run(launcher, "--stop"))["data"]["state"] == "stopped"
    try:
        restarted = connect()
        assert restarted["generation"] == first["generation"]
        assert restarted["state"] == "running"
    finally:
        assert json.loads(run(launcher, "--stop"))["data"]["state"] == "stopped"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(folder))
