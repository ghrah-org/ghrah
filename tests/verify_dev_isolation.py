# SPDX-License-Identifier: Apache-2.0
"""以只读方式对照正在运行的日用 Observer，在临时开发实例写入虚构样本。"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from mei.application.offline import apply, preview
from mei.native_artifact import execution_target
from mei.package_allocation import encode_record

from ghrah_toolchain import snapshot
from ghrah_toolchain.dev_environment import locate, open_environment
from ghrah_toolchain.dev_runtime import assemble_trial, run_trial
from ghrah_toolchain.layout import DistroToml
from ghrah_toolchain.runtime_ref import RuntimeRefManager

PROJECT = "subject/project/"
KINDS = ("provider", "endpoint", "mcp-provider", "mcp-server")
READS = {"agentconf/" + k + "-list" for k in KINDS} | {PROJECT + "project-list"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


class LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Desktop:
    def __init__(self, url, *, writable=False):
        require(re.fullmatch(r"http://127[.]0[.]0[.]1:[0-9]+", url), "只接受本机回环地址")
        self.url = url
        self.writable = writable

    def post(self, route, **body):
        require(self.writable or route in READS, "日用桌面只允许查询列表")
        req = Request(
            self.url + "/api/" + route,
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        with build_opener(ProxyHandler({}), LocalOnly()).open(req, timeout=15) as response:
            return json.load(response)

    def inventory(self):
        result = {}
        for route in sorted(READS):
            rows, cursor = [], None
            while True:
                page = self.post(route, **({"cursor": cursor} if cursor else {}))
                rows.extend(page["items"])
                cursor = page.get("next_cursor")
                if not cursor:
                    break
            # 比较全部页，只在内存中保留查询结果，不向报告写入日用配置。
            result[route] = rows
        return result


def deploy(env, index, *, update=False):
    action = "update" if update else "add"
    opts = dict(root=env.mei_root, root_id="ghrah", index=index)
    selection = preview(action, ["ghrah"], **opts)
    require(selection["compatible"], "本机无法安装这份组合")
    apply(action, ["ghrah"], **opts, plan=encode_record(selection["plan"]), operation=action)
    report = assemble_trial(env)
    run_trial(env, "update" if update else "install")
    return report


def setup(root, args):
    home = root / "trial"
    home.mkdir(mode=0o700)
    (home / "environment.toml").write_text(
        f'schema=1\nid="{uuid4().hex}"\nname="trial"\ntarget="{execution_target()}"\n',
        encoding="utf-8",
    )
    env = open_environment(
        locate(directory=home, bases=SimpleNamespace(user_cache_path=root / "cache"))
    )
    shutil.copytree(args.wheels, env.wheels)
    return env, deploy(env, args.index)


def start(env, daily):
    run_trial(env, "start")
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        state = run_trial(env, "status")
        url = state.get("addresses", {}).get("observer")
        if state["state"] == "running" and state.get("init", {}).get("live") and url:
            require(url != daily.url, "两实例地址冲突")
            require(state["generation"] == env.trial.current.resolve().name, "开发代不符")
            return Desktop(url, writable=True)
        require(state["state"] not in {"failed", "stopped"}, "试验实例启动失败")
        time.sleep(0.25)
    raise TimeoutError("试验实例未就绪")


def seed(dev, env):
    post = dev.post
    post("agentconf/status")
    require(not any(dev.inventory().values()), "新实例读到了已有业务数据")
    post(
        "agentconf/provider-create",
        config=dict(
            name="开发测试连接",
            provider_type="openai",
            base_url="https://model.invalid/v1",
            api_key="offline-fixture",
        ),
    )
    post(
        "agentconf/endpoint-create",
        config=dict(
            name="开发测试模型",
            provider_name="开发测试连接",
            model_name="fixture",
            api_format="openai.chat_completions",
        ),
    )
    identity = post(
        "agentconf/mcp-provider-create",
        config=dict(
            name="开发工具身份",
            api_key="offline-tool-fixture",
            default_binding=dict(
                target="http_header", name="Authorization", value_template="Bearer {{auth}}"
            ),
        ),
    )
    post(
        "agentconf/mcp-server-create",
        config=dict(
            name="开发工具服务",
            transport="streamable_http",
            settings=dict(url="https://tool.invalid/mcp"),
            auth=dict(mode="provider", provider_id=identity["id"], binding_mode="inherit"),
        ),
    )
    project = post(PROJECT + "project-create", request_id="dev-project", name="开发测试项目")
    pid = project["project_id"]
    path = env.workspaces / "example"
    path.mkdir(parents=True)
    (path / "demo.txt").write_text("before")
    listing = post(PROJECT + "workspace-list", project_id=pid)
    mount = post(
        PROJECT + "workspace-attach",
        project_id=pid,
        expected_revision=listing["revision"],
        request_id="dev-dir",
        name="开发测试目录",
        path=str(path),
    )
    protected_paths = [env.agentconf_db.parent, env.trial.data / "subject-project"]
    if (Path.home() / ".local/share/ghrah-observer-desktop/state").is_dir():
        protected_paths.append(Path.home() / ".local/share/ghrah-observer-desktop/state")
    for i, protected in enumerate(protected_paths):
        try:
            post(
                PROJECT + "workspace-attach",
                project_id=pid,
                expected_revision=mount["revision"],
                request_id=f"protected-{i}",
                name="私有数据",
                path=str(protected),
            )
        except HTTPError as exc:
            require(
                exc.code == 403 and json.load(exc)["error"] == "WORKSPACE_PATH_PROTECTED",
                "工作区未按路径策略拒绝",
            )
        else:
            raise ValueError("允许了私有数据挂载")
    return pid, mount["workspace_id"]


def check(dev, env, pid, wid):
    items = dev.inventory()
    require(all(len(rows) == 1 for rows in items.values()), "开发样本数量异常")
    keys = [items["agentconf/" + k + "-list"][0]["id"] for k in KINDS]
    auth = dev.post("agentconf/mcp-server-resolve", id=keys[-1])["auth"]
    require(auth["provider_id"] == keys[2], "MCP 身份关联变化")
    endpoints = dev.post("subject/agent-templates/endpoints")
    require("开发测试模型" in json.dumps(endpoints, ensure_ascii=False), "项目服务未读到测试模型")
    require(items[PROJECT + "project-list"][0]["project_id"] == pid, "项目变化")
    listing = dev.post(PROJECT + "workspace-list", project_id=pid)
    (mount,) = listing["items"]
    require(
        mount["workspace_id"] == wid
        and mount["available"]
        and mount["path"] == str(env.workspaces / "example"),
        "工作区挂载丢失或错误",
    )
    require(
        env.agentconf_db.is_file() and not (env.home / ".agentconf/config.db").exists(),
        "未使用显式 AgentConf 数据库",
    )
    require(
        (env.trial.data / "subject-project/projects" / pid / ".ghrah-workspaces.sqlite3").is_file(),
        "项目挂载库位置错误",
    )
    return items


def verify(args):
    daily = Desktop(args.daily_url)
    before = daily.inventory()
    with tempfile.TemporaryDirectory(prefix="jx-trial-") as tmp:
        env, report = setup(Path(tmp).resolve(), args)
        addresses = []
        upgraded = None
        try:
            dev = start(env, daily)
            addresses.append(dev.url)
            pid, wid = seed(dev, env)
            original = check(dev, env, pid, wid)
            require(daily.inventory() == before, "日用桌面的业务列表发生变化")
            if args.playwright:
                subprocess.run(
                    [
                        "node",
                        Path(__file__).with_suffix(".mjs"),
                        args.playwright.resolve(),
                        daily.url,
                        dev.url,
                    ],
                    check=True,
                    timeout=55,
                )
            run_trial(env, "stop")
            layout = env.trial
            if args.next_index:
                old = layout.current.resolve(strict=True)
                upgrade = deploy(env, args.next_index, update=True)
                upgraded = upgrade["base_profile"]["sha256"]
                require(old != layout.current.resolve(strict=True), "试验实例未换代")
                dev = start(env, daily)
                addresses.append(dev.url)
                require(check(dev, env, pid, wid) == original, "升级后业务数据变化")
                require(daily.inventory() == before, "开发升级影响日用桌面")
                run_trial(env, "stop")
            require(run_trial(env, "status")["state"] == "stopped", "拍取快照需要停机")
            cfg = DistroToml.load(layout.root)
            entry = RuntimeRefManager(root=env.ghrah_home).resolve("trial")
            saved = snapshot.take(
                layout, cfg, old_entry=entry, new_entry=entry, source="trial", gate="trial"
            )
            require((saved / "data/agentconf/config.db").is_file(), "快照漏掉了设置库")
            marker = env.workspaces / "example/demo.txt"
            marker.write_text("after")
            dev = start(env, daily)
            addresses.append(dev.url)
            require(check(dev, env, pid, wid) == original, "重启后数据发生变化")
            dev.post(PROJECT + "project-create", request_id="transient", name="恢复前临时项目")
            require(len(dev.inventory()[PROJECT + "project-list"]) == 2, "没有写入临时项目")
            run_trial(env, "stop")
            require(run_trial(env, "status")["state"] == "stopped", "快照恢复需要停机")
            snapshot.restore(layout, cfg, saved)
            dev = start(env, daily)
            addresses.append(dev.url)
            require(
                check(dev, env, pid, wid) == original and marker.read_text() == "after", "恢复异常"
            )
            require(daily.inventory() == before, "开发实例恢复影响日用桌面")
        finally:
            run_trial(env, "stop")
        require(daily.inventory() == before, "日用实例不可用或业务数据发生变化")
        return dict(
            base=report["base_profile"]["sha256"],
            upgraded=upgraded,
            members=len(report["packages"]),
            daily=daily.url,
            development=addresses,
            daily_lists_unchanged=True,
            fresh_empty=True,
            model_and_mcp=True,
            project_and_workspace=True,
            protected_paths=True,
            restart=True,
            snapshot_restore=True,
            workspace_file_preserved=True,
            browser=bool(args.playwright),
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--daily-url", required=True)
    parser.add_argument("--index", type=Path, required=True)
    parser.add_argument("--next-index", type=Path)
    parser.add_argument("--wheels", type=Path, required=True)
    parser.add_argument("--playwright", type=Path)
    print(json.dumps(verify(parser.parse_args())))
