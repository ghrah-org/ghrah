# SPDX-License-Identifier: Apache-2.0
"""使用独立用户目录验证 Apple Silicon 离线桌面。"""

import json
import os
import platform
import re
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import ProxyHandler, build_opener

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_linux import diagnostics
from verify_macos import libraries
from verify_nightly_chat import Model, chat

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.macos_arm64 import (
    APP,
    ROOT,
    TARGET,
    ZIP,
    output,
    read,
    require,
    run,
    sha,
    write,
)


def diagnose(instance, status):
    info = diagnostics(instance, status)
    # 限定异常类型和代码位置，禁止打印原始日志、状态和模型配置。
    for log in (instance / "logs").glob("*.log"):
        if log.is_symlink():
            continue
        with log.open("rb") as stream:
            stream.seek(max(0, log.stat().st_size - 65536))
            text = stream.read().decode(errors="replace")
        info["frames"] = re.findall(r'/([a-zA-Z_0-9]+\.py)", line (\d+)', text)[-12:]
        info["exceptions"] = re.findall(
            r"\b[A-Za-z]+(?:Error|Exception)\b|Errno \d+|AF_UNIX path too long", text
        )[-10:]
    print("启动诊断", info, flush=True)


def exercise(root, home, launcher=None):
    data = root.parent / "data" if launcher else home / "data"
    env = {
        "HOME": str(home),
        "XDG_DATA_HOME": str(data),
        "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
        "LANG": "en_US.UTF-8",
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
    }
    instance = data / "ghrah-observer-desktop/state/instances/desktop"

    def action(name):
        if launcher:
            cmd = [launcher, "--verify" if name == "open" else "--" + name]
        else:
            cmd = [root / "bin/python", "-IB", root / "runtime.py", name]
        return json.loads(subprocess.check_output(cmd, cwd=home, env=env, timeout=330))[
            "data"
        ]

    @contextmanager
    def session():
        try:
            status = action("open")
            require(
                status["state"] == "running"
                and status["init"]["live"]
                and len(status["init"]["services"]) == 10
                and all(
                    v["phase"] == "ready" for v in status["init"]["services"].values()
                ),
                "实例服务未全部就绪",
            )
            url = status["addresses"]["observer"] + "/desktop"
            with build_opener(ProxyHandler({})).open(url, timeout=5) as response:
                require(response.status == 200 and response.url == url, "桌面响应异常")
            yield status
        except BaseException:
            if (instance / "current").exists():
                diagnose(instance, action("status"))
            raise
        finally:
            if (instance / "current").exists():
                require(action("stop")["state"] == "stopped", "未确认停机")

    if not launcher:
        action("install")
        # 首装没有上次端口记录。不得接管其他监听者，也不能留下失败会话。
        plan = read(root / "release/runtime-plan.json")
        port = plan["services"]["observer"]["settings"]["port"]
        with socket.socket() as busy:
            busy.bind(("127.0.0.1", port))
            busy.listen()
            result = subprocess.run(
                [root / "bin/python", "-IB", root / "runtime.py", "open"],
                check=False,
                cwd=home,
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            require(
                result.returncode != 0
                and f"端口 {port} 已被占用" in result.stderr
                and action("status")["state"] == "stopped",
                "端口冲突处理不符",
            )
    with session() as first:
        require(
            (instance / "current/env/.venv/bin/python")
            .resolve()
            .is_relative_to(root / "python"),
            "实例未使用随包 Python",
        )
        require(action("open")["pid"] == first["pid"], "重复打开创建了多个实例")
        if launcher:
            with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
                thread = Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    chat(
                        first["addresses"]["observer"],
                        f"http://127.0.0.1:{server.server_port}/v1",
                    )
                finally:
                    server.shutdown()
                    thread.join()
    with session() as second:
        require(second["generation"] == first["generation"], "重启后安装代改变")
    print("冷启动、桌面页面、重复连接、停机重开通过")
    return first["generation"]


def verify(folder, home):
    receipt = read(folder / "build.json")
    require(
        receipt["target"] == TARGET
        and receipt["archive"] == sha(folder / ZIP)
        and receipt["commit"] == output("git", "rev-parse", "HEAD"),
        "交接件不匹配",
    )
    run("ditto", "-x", "-k", folder / ZIP, home)
    app = home / APP
    run("codesign", "--verify", "--deep", "--strict", app)
    binaries = app / "Contents/MacOS"
    launcher = binaries / "ghrah-desktop"
    host = binaries / "ghrah-observer-tauri"
    for exe in (launcher, host):
        require(output("lipo", "-archs", exe) == "arm64", "程序架构不符")
    require(sha(host) == receipt["host"], "宿主摘要不符")
    libraries(host, "arm64")
    subprocess.run([host, "--verify-webview"], check=True, timeout=45)
    digest = sha(app / "Contents/Resources/runtime.tar.gz")
    require(digest == receipt["runtime"], "运行时摘要不符")
    root = (
        home
        / "Library/Application Support/org.ghrah.desktop.arm64"
        / digest
        / "runtime"
    )
    generation = exercise(root, home, launcher)
    require(sha(root / "release/runtime-plan.json") == receipt["plan"], "安装计划不符")
    write(
        folder.parent / "acceptance.json",
        {
            "archive": receipt["archive"],
            "commit": receipt["commit"],
            "generation": generation,
            "target": TARGET,
            "macos": platform.mac_ver()[0],
            "checks": [
                "codesign",
                "arm64",
                "webview",
                "install",
                "services",
                "desktop",
                "reconnect",
                "chat",
                "restart",
                "stop",
            ],
        },
    )


if __name__ == "__main__":
    require(
        (platform.system(), platform.machine()) == ("Darwin", "arm64"),
        "需要 Apple Silicon",
    )
    with tempfile.TemporaryDirectory(prefix="ghrah mac ") as tmp:
        home = Path(tmp).resolve()
        if sys.argv[1:] == ["runtime"]:
            exercise(ROOT / ".build/mac/runtime", home)
        else:
            verify(ROOT / "candidate", home)
