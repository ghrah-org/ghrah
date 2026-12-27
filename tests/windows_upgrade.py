"""在普通用户的 Windows 桌面会话中验证两个受信安装器，使用全新测试目录。"""

import argparse
import hashlib
import json
import os
import socket
import sqlite3
import subprocess
import tomllib
import traceback
from contextlib import closing
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent
APP = ROOT / "Desk App"
INSTANCE = ROOT / "s/ghrah-observer-desktop/state/instances/desktop"
PYTHON = APP / "runtime/python/cpython-3.15.2-windows-x86_64-none/python.exe"
CURRENT = INSTANCE / "current"
PROJECT = ("upgrade_r8", "测试项目七", "升级前业务数据", 0, 4, "pause")
DB = Path("data/subject-project/project.sqlite3")
DOC = Path("data/用户 文档.txt")
CONFIG = Path("distro.toml")
EXTRA = APP / "用户说明.txt"


def log(*parts):
    with (ROOT / "result.log").open("a", encoding="utf-8") as stream:
        print(*parts, file=stream)


def digest(file):
    return hashlib.sha256(file.read_bytes()).hexdigest()


def setup(revision):
    # NSIS 按原始命令行解析末尾的 /D=。即使路径中含空格也不能给它加引号。
    exe = ROOT / f"r{revision}.exe"
    subprocess.run(f'"{exe}" /S /D={APP}', executable=exe, check=True, timeout=240)
    assert PYTHON.is_file() and (APP / "host.json").is_file(), APP
    log("install", revision, "exit=0")


def runtime(action):
    raw = subprocess.check_output(
        [PYTHON, "-I", "-B", APP / "runtime/runtime.py", action], timeout=150
    )
    return json.loads(raw)["data"]


def status(revision, running):
    data = runtime("status")
    plan = json.loads((CURRENT / "runtime-plan.json").read_bytes())
    profile = plan["assembly"]["profile"]
    assert profile["id"] == "ghrah" and profile["revision"] == revision, profile
    assert data["installation"]["generation"] == CURRENT.resolve().name
    assert data["state"] == ("running" if running else "stopped"), data["state"]
    log(revision, data["state"], CURRENT.resolve().name, "pid", data.get("pid"))
    if running:
        assert (
            data["init"]["live"] and data["pid"] and len(data["init"]["services"]) == 10
        )
        url = data["addresses"]["observer"]
        with build_opener(ProxyHandler({})).open(
            url + "/shell/app.js", timeout=6
        ) as response:
            assert response.status == 200
            assert (
                response.read()
                == (
                    APP / "runtime/release/packages/ghrah-observer/web/shell/app.js"
                ).read_bytes()
            )
        log("live services=10, HTTP app.js verified")
    return data.get("pid")


def launch(revision):
    if revision < 7:
        # 老宿主还没有 --verify-desktop，用同一安装器提供的运行入口核对实时服务。
        runtime("open")
        return status(revision, True)
    subprocess.run(
        [APP / "ghrah-observer-tauri.exe", "--verify-desktop"],
        cwd=APP,
        check=True,
        timeout=135,
    )
    return status(revision, True)


def seed():
    db = INSTANCE / DB
    assert db.is_file()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "insert into projects(project_id,name,description,archived,revision,on_restart) values(?,?,?,?,?,?)",
            PROJECT,
        )
    file = INSTANCE / CONFIG
    file.write_bytes(
        file.read_bytes().replace(b"snapshot_keep = 3", b"snapshot_keep = 4")
        + b'\n[runtime.env]\nGHRAH_SUBJECT_UPGRADE_TEST = "preserved"\n'
    )
    assert tomllib.loads(file.read_text(encoding="utf-8"))["data"]["snapshot_keep"] == 4
    (INSTANCE / DOC).write_text("旧版用户数据\n", encoding="utf-8")
    EXTRA.write_text("用户文件", encoding="utf-8")
    return {f: digest(INSTANCE / f) for f in (DB, DOC, CONFIG)}


def check_data(before, old, live=False):
    assert EXTRA.read_text(encoding="utf-8") == "用户文件"
    assert old.is_dir() and CURRENT.resolve() != old
    (snapshot,) = (INSTANCE / "snapshots").glob("*/META.toml")
    info = tomllib.loads(snapshot.read_text(encoding="utf-8"))
    assert (
        info["old_version"] == old.name
        and info["new_version"] == CURRENT.resolve().name
    )
    for root in (INSTANCE, snapshot.parent):
        for path, value in before.items():
            if (
                root != INSTANCE
                and path == CONFIG
                or live
                and root == INSTANCE
                and path == DB
            ):
                continue
            assert digest(root / path) == value, path
        with closing(
            sqlite3.connect((root / DB).as_uri() + "?mode=ro", uri=True)
        ) as db:
            assert db.execute("pragma integrity_check").fetchone() == ("ok",)
            row = db.execute(
                "select project_id,name,description,archived,revision,on_restart from projects where project_id=?",
                (PROJECT[0],),
            ).fetchone()
            assert row == PROJECT, row
    log(
        "project, SQLite integrity, restart policy, config, document, extra file and snapshot verified"
    )
    return snapshot


def main():
    if not __debug__ or os.name != "nt" or (ROOT / "s").exists() or APP.exists():
        raise RuntimeError("只在全新 Windows 目录中开启断言运行")
    os.chdir(ROOT)
    os.environ.update(
        LOCALAPPDATA=str(ROOT / "s"),
        WEBVIEW2_USER_DATA_FOLDER=str(ROOT / "webview"),
        PATH=os.pathsep.join(
            [os.environ["SystemRoot"] + "\\System32", os.environ["SystemRoot"]]
        ),
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old_sha")
    parser.add_argument("new_sha")
    parser.add_argument("--previous", type=int, default=7)
    parser.add_argument("--current", type=int, default=8)
    args = parser.parse_args()
    previous, current = args.previous, args.current
    assert 0 < previous < current
    for rev, expected in ((previous, args.old_sha), (current, args.new_sha)):
        assert digest(ROOT / f"r{rev}.exe") == expected.lower()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 4112))
    setup(previous)
    try:
        launch(previous)
        runtime("stop")
        status(previous, False)
        before = seed()
        old = CURRENT.resolve()
        launch(previous)
        setup(current)
        status(current, False)
        snap = check_data(before, old)
        pid = launch(current)
        check_data(before, old, True)
        setup(current)
        assert status(current, True) == pid
        assert check_data(before, old, True) == snap
        log("repeat install retained pid and single snapshot")
    finally:
        if runtime("status")["state"] == "running":
            runtime("stop")
    status(current, False)
    log("PASS")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("FAIL", traceback.format_exc())
        raise
