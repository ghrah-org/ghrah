# SPDX-License-Identifier: Apache-2.0
"""Linux 开发桌面跨终端验收。只在新建的临时外置环境写入虚构样本。"""

import argparse
import errno
import json
import os
import pty
import select
import shutil
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from verify_dev_isolation import Desktop, check, require, seed

from ghrah_toolchain.dev_environment import locate, open_environment


def terminal(command, cwd, *, cache=None):
    """每次创建新的控制终端，等命令和 shell 退出，再关闭主端。"""
    env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "USER") if key in os.environ}
    if cache:
        env["XDG_CACHE_HOME"] = str(cache)
    pid, fd = pty.fork()
    if not pid:
        os.chdir(cwd)
        os.execve("/bin/sh", ["sh", "-c", '"$@"; exit $?', "sh", *command, "--json"], env)
    output = bytearray()
    try:
        while select.select([fd], [], [], 180)[0]:
            try:
                block = os.read(fd, 8192)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                break
            if not block:
                break
            output.extend(block)
        else:
            raise TimeoutError("命令退出后终端未释放")
    finally:
        os.close(fd)
        _, status = os.waitpid(pid, 0)
    require(status == 0, output.decode(errors="replace"))
    receipt = json.loads(output)
    require(receipt["scope"] == "env" and receipt["schema"] == 1, "开发环境回执不匹配")
    return receipt["data"]


def desktop(state):
    require(state["state"] == "running" and state["desktop"].endswith("/desktop"), "桌面未就绪")
    return Desktop(state["desktop"].removesuffix("/desktop"), writable=True)


def verify(root, cli, source, wheels):
    path = root / "外置 环境"
    cache = root / "cache"

    def call(action, *args):
        cwd = root if action in {"start", "init"} else Path.home()
        return terminal([cli, "env", action, "--env-dir", path, *args], cwd, cache=cache)

    require(call("status")["state"] == "uninitialized" and not path.exists(), "查询创建了目录")
    partial = root / "缺件"
    partial.mkdir()
    shutil.copy(next(wheels.glob("*.whl")), partial)
    try:
        call("init", "--from-repo", source, "--wheels", partial)
    except ValueError:
        interrupted = call("status")
        require(interrupted["state"] == "incomplete", "缺件未留下可重试的环境")
    else:
        raise ValueError("缺少依赖时不应安装成功")
    initial = call("init", "--wheels", wheels)
    require(initial["id"] == interrupted["id"], "重试改变了环境身份")
    location = locate(directory=path, bases=SimpleNamespace(user_cache_path=cache / "ghrah"))
    env = open_environment(location)
    require(initial["id"] == env.id.hex and initial["state"] == "stopped", "环境选择错误")
    require(not env.project_source.samefile(source), "沿用了外部源")
    try:
        first = call("start")
        time.sleep(1)
        require(first == call("status") == call("start"), "终端退出后实例丢失或重复启动")
        dev = desktop(first)
        ids = seed(dev, env)
        original = check(dev, env, *ids)
        require(call("stop")["state"] == "stopped", "停机失败")
        cache.rename(root / "旧缓存")
        reopened = call("init")
        require(all(reopened[k] == v for k, v in initial.items()), "重复初始化改变了安装")
        second = call("start")
        require(second == call("status") and first["pid"] != second["pid"], "没有重新启动")
        require(first["id"] == second["id"] == initial["id"], "开发环境发生变化")
        require(first["generation"] == second["generation"] == initial["generation"], "安装代变化")
        require(original == check(desktop(second), env, *ids), "重启后业务数据发生变化")
        require((env.workspaces / "example/demo.txt").read_text() == "before", "工作区文件变化")
        return dict(
            generation=initial["generation"],
            first=first["pid"],
            second=second["pid"],
            restored=["provider", "endpoint", "mcp-provider", "mcp-server", "project", "workspace"],
        )
    finally:
        require(call("stop")["state"] in {"stopped", "failed"}, "临时开发桌面未停止")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--from-repo", type=Path, required=True)
    parser.add_argument("--wheels", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        report = verify(
            Path(tmp),
            Path(sys.executable).with_name("ghrah"),
            args.from_repo.resolve(strict=True),
            args.wheels.resolve(strict=True),
        )
        print(json.dumps(report, ensure_ascii=False))
