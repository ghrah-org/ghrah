# SPDX-License-Identifier: Apache-2.0
"""从系统包的程序目录验证冷启动、重开与停机。"""

import argparse
import json
import re
import subprocess
import tempfile
from contextlib import contextmanager
from importlib.util import MAGIC_NUMBER, cache_from_source, source_hash
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def diagnostics(instance, status):
    """只摘取已知状态、计划内服务及错误码。原始回执和日志可能含凭据。"""
    state = status.get("state")
    result = {
        "state": state
        if state in {"starting", "running", "failed", "stopped"}
        else "unknown"
    }
    errors = [str(status.get("error", ""))]
    if status.get("log"):
        log = Path(status["log"])
        if (
            log.is_file()
            and log.resolve().parent == instance.resolve() / "logs"
            and log.suffix == ".log"
        ):
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 65536))
                for line in stream.read().decode(errors="replace").splitlines():
                    if not line.startswith("{"):
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("event") != "failed":
                        continue
                    if record.get("phase") in {
                        "startup",
                        "launch",
                        "handshake",
                        "boot",
                        "running",
                        "shutdown",
                    }:
                        result["phase"] = record["phase"]
                    if type(record.get("kernel_exit_code")) is int:
                        result["kernel_exit_code"] = record["kernel_exit_code"]
                    errors.append(str(record.get("error", "")))
    # 正常收尾列表里的名称只表示已停止，不能归为故障服务。
    text = " ".join(error.partition("，Manager 已停止")[0] for error in errors)
    if "回复等待到期，不能据此判定端点失效" in text:
        text += " RPC_TIMEOUT"
    plan = instance / "current/runtime-plan.json"
    if plan.is_file():
        result["services"] = [
            name
            for name in json.loads(plan.read_bytes())["services"]
            if re.fullmatch("[a-z][a-z0-9-]{0,63}", name)
            and re.search(
                r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", text, re.ASCII
            )
        ]
    result["codes"] = sorted(
        set(
            re.findall(
                r"Errno [0-9]{1,5}\b|\b[A-Z][A-Z0-9_]{1,48}_(?:FAILED|ERROR|TIMEOUT|UNAVAILABLE|DENIED|NOT_FOUND)\b|TimeoutError|启动超时|连接已结束",
                text,
            )
        )
    )[:10]
    return result


def connect(run, root):
    return json.loads(
        run(root / "bin/python", "-I", "-B", root / "runtime.py", "open")
    )["data"]


@contextmanager
def desktop(run, root, data):
    launcher = root / "ghrah-desktop"

    def stop():
        if json.loads(run(launcher, "--stop"))["data"]["state"] != "stopped":
            raise RuntimeError("桌面实例未停止")

    try:
        yield connect(run, root)
    except BaseException as original:
        try:
            status = json.loads(run(launcher, "--status"))["data"]
            instance = data / "ghrah-observer-desktop/state/instances/desktop"
            original.add_note(
                "桌面诊断 "
                + json.dumps(diagnostics(instance, status), ensure_ascii=False)
            )
        except Exception as exc:
            original.add_note(f"诊断失败 {type(exc).__name__}")
        try:
            stop()
        except Exception as exc:
            original.add_note(f"停机复核失败 {type(exc).__name__}")
        raise
    else:
        stop()


def verify(root, tmp_path, *, require_bytecode=False):
    assert (root / "system-package").read_text() == "ghrah-desktop\n"
    assert not (root / "webkit").exists()
    assert not (root / "register.py").exists()
    data = tmp_path / "user data"
    env = {"HOME": str(tmp_path), "XDG_DATA_HOME": str(data), "PATH": "/usr/bin:/bin"}

    def run(*args):
        return subprocess.check_output(args, env=env, cwd=tmp_path, timeout=210)

    if require_bytecode:
        # 在运行随包解释器前核对标准库，避免可写测试目录掩盖缺件。
        (source,) = (root / "python").glob("*/lib/python3.15/json/__init__.py")
        cache = Path(cache_from_source(str(source)))
        header = (
            MAGIC_NUMBER + (3).to_bytes(4, "little") + source_hash(source.read_bytes())
        )
        if not cache.is_file() or cache.read_bytes()[:16] != header:
            raise RuntimeError("随包标准库缺少按源码哈希校验的预编译字节码")
    run(root / "ghrah-desktop", "--install")
    base = data / "ghrah-observer-desktop"
    launcher = root / "ghrah-desktop"
    current = base / "state/instances/desktop/current"
    if require_bytecode:
        # 在首次 open 前检查，防止把启动时生成的缓存当作安装成果。
        module = (
            current
            / "env/.venv/lib/python3.15/site-packages/ghrah/project_runtime/core_management.py"
        )
        if not module.is_file() or not Path(cache_from_source(str(module))).is_file():
            raise RuntimeError("安装代缺少 Core 入口的预编译字节码")
    original = current.lstat()
    assert (current / "env/.venv/bin/python").resolve().is_relative_to(root / "python")
    assert json.loads(run(launcher, "--status"))["data"]["state"] == "stopped"
    assert not (data / "applications/org.ghrah.observer.desktop.desktop").exists()

    with desktop(run, root, data) as first:
        assert first["state"] == "running"
        url = first["addresses"]["observer"] + "/desktop"
        with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
            assert response.status == 200 and response.url == url
        run(root / "ghrah-desktop", "--install")
        second = connect(run, root)
        assert first["pid"] == second["pid"]
        assert first["generation"] == second["generation"]
        assert current.lstat().st_ino == original.st_ino
        assert current.lstat().st_mtime_ns == original.st_mtime_ns
    with desktop(run, root, data) as restarted:
        assert restarted["generation"] == first["generation"]
        assert restarted["state"] == "running"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--require-bytecode", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as folder:
        verify(
            args.root.resolve(strict=True),
            Path(folder),
            require_bytecode=args.require_bytecode,
        )
