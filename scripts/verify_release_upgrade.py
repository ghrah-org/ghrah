# SPDX-License-Identifier: Apache-2.0
"""只在隔离测试目录中，用原安装的解释器及已核验的外置启动器重放升级。"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def check(value, message):
    if not value:
        raise ValueError(message)


def request(address, route, **payload):
    url = address + "/api/" + route
    req = Request(
        url, json.dumps(payload).encode(), {"Content-Type": "application/json"}
    )
    with build_opener(ProxyHandler({})).open(req, timeout=10) as response:
        return json.load(response)


class Samples:
    """通过正在运行的服务读写项目、Room 和不含真实密钥的模型设置。"""

    def __init__(self, root, folder):
        self.root = root
        self.folder = folder
        self.config = root / "distro.toml"
        self.marker = folder / "九夏 文稿.txt"
        self.route = "subject/project/"

    def prepare(self):
        self.folder.mkdir()
        self.marker.write_bytes("九夏\r\n离线升级样本\n".encode("utf-8-sig"))
        raw = self.config.read_bytes()
        check(b"snapshot_keep = 3" in raw, "只接受新装的测试实例")
        self.config.write_bytes(raw.replace(b"snapshot_keep = 3", b"snapshot_keep = 4"))
        self.hashes = [digest(self.config), digest(self.marker)]

    def seed(self, address):
        self.project = request(
            address,
            self.route + "project-create",
            name="升级验收",
            request_id="accept-project",
        )["project_id"]
        self.room = request(
            address,
            self.route + "room-create",
            project_id=self.project,
            name="升级前 Room",
            request_id="accept-room",
        )["room_id"]
        request(
            address,
            "agentconf/provider-create",
            config={
                "name": "离线模型设置",
                "provider_type": "openai",
                "base_url": "http://127.0.0.1:1/v1",
                "api_key": "acceptance-only",
            },
        )
        self.model = request(address, "agentconf/provider-list")["items"]
        check(
            len(self.model) == 1 and self.model[0]["api_key_configured"],
            "模型配置写入失败",
        )
        self.verify(address)

    def verify(self, address):
        check(
            self.hashes == [digest(self.config), digest(self.marker)],
            "配置或中文文本已变化",
        )
        projects = request(address, self.route + "project-list")["items"]
        rooms = request(address, self.route + "room-list", project_id=self.project)[
            "items"
        ]
        check(any(p["project_id"] == self.project for p in projects), "项目未保留")
        check(any(r["room_id"] == self.room for r in rooms), "Room 未保留")
        models = request(address, "agentconf/provider-list")["items"]
        check(
            self.model == models and "acceptance-only" not in json.dumps(models),
            "模型配置或脱敏异常",
        )
        try:
            request(
                address,
                self.route + "workspace-attach",
                project_id=self.project,
                name="禁止挂载内部目录",
                expected_revision=0,
                path=str(self.root / "data/init"),
                request_id="deny-" + str(time.time_ns()),
            )
        except HTTPError as error:
            if error.code != 403:
                raise
            error.close()
        else:
            raise ValueError("应拒绝将内部目录挂载为工作区")


def monitor(address, done, failed):
    """采样 Observer 静态入口，报告首个失败到恢复的时段。"""
    opener = build_opener(ProxyHandler({}))
    while not done.is_set():
        start = time.monotonic()
        try:
            with opener.open(address + "/shell/app.js", timeout=1) as response:
                response.read(1)
            if len(failed) == 1:
                failed.append(time.monotonic())
        except OSError:
            if not failed:
                failed.append(start)
        done.wait(0.1)


def interrupt(app, options, root):
    """只在子进程注入退出点，保留候选文件和正式回执。"""
    import desktop_update
    from desktop_session import Session

    update = Session.update

    def fail(self, *args):
        if "--confirm" in args:
            check(
                read(root / ".local-update.json")["state"] == "validating", "退出点不符"
            )
            os._exit(77)
        return update(self, *args)

    Session.update = fail
    sys.argv = ["desktop_update.py", "--app", str(app), *options]
    desktop_update.main()
    raise RuntimeError("没有触发退出点")


def verify_launcher(lab, pin):
    check(digest(lab / "artifacts.json") == pin, "未授权的更新清单")
    suffix = ".zip" if os.name == "nt" else ".tar.gz"
    platform = "windows-x86_64" if os.name == "nt" else "linux-x86_64"
    packages = read(lab / "artifacts.json")["packages"]
    for part in ("host", "base", "launcher"):
        name = part + suffix
        check(
            digest(lab / name) == packages[platform + "/" + name]["sha256"],
            "归档摘要不符",
        )
    if os.name == "nt":
        with zipfile.ZipFile(lab / "launcher.zip") as archive:
            files = {
                n: archive.read(n) for n in archive.namelist() if not n.endswith("/")
            }
    else:
        with tarfile.open(lab / "launcher.tar.gz") as archive:
            files = {
                m.name: archive.extractfile(m).read() for m in archive if m.isfile()
            }
    actual = {}
    folder = lab / "launcher"
    check(folder.resolve() == folder, "启动器目录重定向")
    for path in folder.iterdir():
        check(path.is_file() and not path.is_symlink(), "不允许额外的启动器输入")
        actual["launcher/" + path.name] = path.read_bytes()
    check(actual == files, "启动器与归档不同")
    return {
        part: packages[platform + "/" + part + suffix]["pin"]
        for part in ("host", "base")
    }


def window_busy(session, attempt):
    """只控制本次启动的原生窗口，拒绝更新时窗口必须仍在运行。"""
    command = session._host_command(*([] if os.name == "nt" else ["--bundled"]))
    if command[0] == "bwrap":
        command.insert(1, "--die-with-parent")
    proc = subprocess.Popen(command, cwd=session.app)
    try:
        time.sleep(5)
        check(proc.poll() is None, "窗口未保持运行")
        attempt()
        check(proc.poll() is None, "更新器关闭了窗口")
    finally:
        if proc.poll() is None:
            if command[0] == "bwrap":
                # bwrap 本身是父进程，先让它回收本次创建的窗口。
                import psutil

                for child in psutil.Process(proc.pid).children(recursive=True):
                    if child.name().startswith("ghrah-observer"):
                        child.terminate()
            else:
                proc.terminate()
        proc.wait(timeout=20)


def run(args):
    lab = Path.cwd().resolve()
    app = args.app.resolve(strict=True)
    data = (lab / args.data).resolve(strict=True)
    check(data.parent == lab and app.is_relative_to(lab), "安装和实例必须位于隔离目录")
    os.environ.update(
        LOCALAPPDATA=str(data),
        XDG_DATA_HOME=str(data),
        WEBVIEW2_USER_DATA_FOLDER=str(data / "webview"),
        UV_OFFLINE="1",
        UV_NO_INDEX="1",
        UV_PYTHON_DOWNLOADS="never",
    )
    state = data / "ghrah-observer-desktop/state"
    root = state / "instances/desktop"
    check(root.resolve(strict=True) == root, "实例路径不能重定向")
    check(data.name == args.data and args.data.isalnum(), "数据目录必须是独立子目录")
    pins = verify_launcher(lab, args.artifacts_sha256)
    launcher = lab / "launcher"
    sys.path.insert(0, str(launcher))
    os.environ["PYTHONUTF8"] = "1"
    if args.interrupt:
        interrupt(app, args.interrupt, root)
    import desktop_update
    import runtime
    from desktop_session import Session

    def session():
        record = desktop_update._read(state, app, state / "desktop-update.json")
        return Session(state, app, record["active"])

    def live():
        session().bind()
        data = runtime.connect(state)["data"]
        check(data["init"]["live"] and data["state"] == "running", "未就绪")
        check(
            data["installation"]["generation"] == (root / "current").resolve().name,
            "活动代不一致",
        )
        return data["addresses"]["observer"], data["pid"]

    def profile(revision):
        plan = read(root / "current/runtime-plan.json")
        identity = plan["assembly"]["profile"]
        check(
            identity["id"] == "ghrah" and identity["revision"] == revision,
            "组合修订不符",
        )
        return identity["sha256"]

    def invoke(label, options, *, crash=False, rejection=None):
        command = [sys.executable, "-I", "-B"]
        if crash:
            command += [
                __file__,
                "--app",
                str(app),
                "--data",
                args.data,
                "--revision",
                str(args.revision),
                "--artifacts-sha256",
                args.artifacts_sha256,
                "--interrupt",
            ]
        else:
            command += [launcher / "desktop_update.py", "--app", app]
        result = subprocess.run(
            [*command, *options],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE if rejection else None,
            check=False,
            timeout=540,
        )
        if rejection:
            (output / (label + ".log")).write_bytes(result.stderr)
            check(
                result.returncode == 1 and rejection.encode() in result.stderr,
                "未按预期拒绝 " + label,
            )
            return
        (output / (label + ".json")).write_bytes(result.stdout)
        check(result.returncode == (77 if crash else 0), label + " 执行失败")
        if not crash:
            return json.loads(result.stdout)

    output = lab / ("proof-" + args.data)
    samples = Samples(root, output)
    old = profile(args.revision)
    check(session().status()["data"]["state"] == "stopped", "需要独占的已停止实例")
    samples.prepare()
    baseline = (root / "current").resolve()
    report = {"revision": args.revision, "profile": old, "samples": []}

    def verify(step, revision):
        address, pid = live()
        samples.verify(address)
        profile(revision)
        check(
            (root / "current").resolve() == (root / "last-good").resolve(), "指针不一致"
        )
        report["samples"].append(step)
        print(step, revision, pid, flush=True)
        return pid

    try:
        address, pid = live()
        samples.seed(address)
        verify("installed", args.revision)
        if args.plan:
            host = ["--host", "host", pins["host"]]
            base = ["--base", "base", pins["base"]]
            if args.faults:
                busy = ["apply", "--saved", "--operation", "occupied", *host]
                window_busy(
                    session(),
                    lambda: invoke("occupied", busy, rejection="关闭桌面窗口"),
                )
                check(verify("occupied", args.revision) == pid, "窗口占用时重启了实例")
            options = [*base, "--plan", args.plan]
            for index in args.index:
                options += ["--index", index]
            if args.joint:
                options += host
            else:
                host_cmd = ["apply", "--saved", "--operation", "host", *host]
                result = invoke("host", host_cmd)
                check(result["state"] == "confirmed", "宿主未确认")
                check(verify("host", args.revision) == pid, "宿主更新重启了实例")
            preview = invoke("preview", ["preview", *options])
            check(preview["requires_stop"], "候选没有实际换代")
            if args.faults:
                blocked = root / "snapshots"
                blocked.touch(exist_ok=False)
                try:
                    invoke(
                        "snapshot",
                        ["apply", "--saved", "--operation", "blocked", *options],
                        rejection="已恢复 blocked",
                    )
                finally:
                    blocked.unlink()
                history = read(state / "desktop-update.json")["history"]
                check(
                    history["blocked"]["state"] == "restored"
                    and history["blocked"]["receipt"]["state"] == "cancelled"
                    and Path(
                        history["blocked"]["receipt"]["configuration"]["snapshots"]
                    )
                    == blocked
                    and (root / "current").resolve() == baseline,
                    "快照失败时未恢复原代",
                )
                verify("snapshot-refused", args.revision)
            if args.recover:
                invoke(
                    "interrupted",
                    ["apply", "--saved", "--operation", "fault", *options],
                    crash=True,
                )
                restored = invoke(
                    "recover", ["recover", "--saved", "--operation", "fault"]
                )
                check(
                    restored["state"] == "restored"
                    and (root / "current").resolve() == baseline,
                    "异常退出后未恢复原代",
                )
                verify("recovered", args.revision)
            update = ["apply", "--saved", "--operation", "upgrade", *options]
            failed = []
            done = threading.Event()
            probe = threading.Thread(target=monitor, args=(live()[0], done, failed))
            probe.start()
            start = time.monotonic()
            try:
                result = invoke("upgrade", update)
                check(result["state"] == "confirmed", "换代未确认")
                new_pid = verify("confirmed", args.target)
            finally:
                done.set()
                probe.join()
            report["elapsed_s"] = round(time.monotonic() - start, 3)
            report["outage_s"] = (
                round(failed[1] - failed[0], 3) if len(failed) == 2 else None
            )
            check(invoke("repeat", update) == result, "重复操作回执变化")
            check(verify("repeat", args.target) == new_pid, "重复操作导致重启")
            report["target"] = profile(args.target)
        report["passed"] = True
    finally:
        if session().status()["data"]["state"] == "running":
            runtime.stop(state)
        report["stopped"] = session().status()["data"]["state"] == "stopped"
        (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
        check(report["stopped"], "未确认停机")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--revision", type=int, required=True)
    parser.add_argument("--data", required=True)
    parser.add_argument("--target", type=int)
    parser.add_argument("--plan")
    parser.add_argument("--index", action="append", default=[])
    parser.add_argument("--artifacts-sha256", required=True)
    parser.add_argument("--faults", action="store_true")
    parser.add_argument("--recover", action="store_true")
    parser.add_argument("--joint", action="store_true")
    parser.add_argument("--interrupt", nargs=argparse.REMAINDER, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.interrupt and (
        bool(args.plan) != bool(args.target)
        or bool(args.index) != bool(args.plan)
        or (args.faults or args.joint or args.recover)
        and not args.plan
    ):
        parser.error("升级需要目标修订、计划和索引")
    run(args)
