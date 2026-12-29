# SPDX-License-Identifier: Apache-2.0
"""从受信交接目录的两代累计源验收同一具名实例，证据写入全新的目录。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from scripts.build import require, sha
from scripts.local_batch import SAMPLES
from scripts.local_source import describe

CASES = {
    "editor": ("editor-21", "editor-22", 9886),
    "agentconf": ("agentconf-previous", "agentconf-service", 64070),
    "agentconf-web": ("agentconf-previous", "agentconf-web", 38808),
    "desktop-web": ("desktop-base", "desktop-web", 38808),
    "desktop-settings": ("desktop-base", "desktop-settings", 64068),
    "desktop-editor": ("desktop-editor-base", "desktop-editor", 9904),
}


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


class Trial:
    def __init__(self, work, handoff):
        work.mkdir()
        self.work = work
        self.source = work / "source"
        self.instance = work / "instances/trial"
        self.env = {
            "HOME": str(work / "home"),
            "GHRAH_HOME": str(self.instance.parent),
            "MEI_HOME": str(work / "client"),
            "MEI_ROOT": str(work / "root"),
            "PATH": os.pathsep.join(
                [
                    str(Path(sys.executable).parent),
                    str(Path(sys.executable).resolve().parent),
                    os.environ["PATH"],
                ]
            ),
            "LANG": "C.UTF-8",
            "UV_CACHE_DIR": str(work / "cache"),
            "UV_OFFLINE": "1",
            "UV_NO_CONFIG": "1",
            "UV_NO_INDEX": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "UV_LINK_MODE": "copy",
            "UV_FIND_LINKS": (handoff / "wheels").as_uri(),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        (work / "home").mkdir()

    def run(self, module, *args, client="client", error=None):
        cmd = [sys.executable, "-m", module, *args]
        stop = args[:2] == ("distro", "stop")
        if not stop:
            cmd.append("--json")
        env = dict(self.env, MEI_HOME=str(self.work / client))
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=env, timeout=120, check=False
        )
        if error is not None:
            require(
                result.returncode and error in result.stderr + result.stdout,
                result.stderr or result.stdout or "预期命令失败",
            )
            return
        require(not result.returncode, f"{cmd}\n{result.stdout}\n{result.stderr}")
        if not stop:
            data = json.loads(result.stdout)
            return data if module == "scripts.local_source" else data["data"]

    def distro(self, action, *args):
        return self.run("ghrah_toolchain", "distro", action, self.instance.name, *args)

    def cli(self, *args, **kwargs):
        return self.run("scripts.local_source", *args, **kwargs)

    def record(self, name, data):
        save(self.work / (name + ".json"), data)
        print(name, data.get("state", ""), flush=True)
        return data

    def sync(self, client):
        self.run(
            "mei",
            "source",
            "add-directory",
            "trial",
            self.source,
            "--target",
            "linux-x86_64-gnu",
            client=client,
        )
        self.run("mei", "source", "use", "trial", client=client)
        data = self.run("mei", "sync", "trial", "--select", "ghrah", client=client)
        return self.record(client + "-sync", data["sources"]["trial"]["transfer"])

    def install(self, source, info):
        """仅在副本上切回第一批索引，让首次登记只看到基线。"""
        base = info["releases"][1]
        shutil.copytree(source, self.source)
        pointer = self.source / "index.json"
        pointer.rename(self.work / "next.json")
        previous = info["history"][0]["previous"]
        shutil.copy2(self.source / "history" / previous / "index.json", pointer)
        require(describe(self.source)["default"] == base["sha256"], "交接源基线不符")
        self.sync("client")
        self.install_baseline(base)

    def install_baseline(self, base):
        opts = ("add", "ghrah", "--root-id", "ghrah")
        initial = self.run("mei", *opts, "-s")
        plan = self.work / "initial.json"
        save(plan, initial["plan"])
        self.run("mei", *opts, "--operation", "install", "--apply-plan", plan)
        dest = self.work / "release"
        self.run(
            "ghrah_toolchain",
            "distro",
            "assemble",
            "ghrah",
            "--root",
            self.work / "root",
            "--out",
            dest,
        )
        require(sha(dest / "runtime-plan.json") == base["plan_sha256"], "基线装配不符")
        self.distro("install", "--release", dest)

    def ready(self, name, *args):
        self.distro("start", *args)
        deadline = time.monotonic() + 50
        while time.monotonic() < deadline:
            status = self.distro("status")
            if status["state"] == "running" and status.get("init", {}).get("live"):
                require(
                    status["generation"] == (self.instance / "current").resolve().name
                    and status["init"]["services"]["observer"]["phase"] == "ready",
                    "Observer 未在选定代就绪",
                )
                return self.record(name, status)
            if status["state"] == "failed":
                break
            time.sleep(0.15)
        raise ValueError(status)

    def project(self, method, **body):
        address = self.distro("status")["addresses"]["observer"]
        request = Request(
            address + "/api/subject/project/" + method,
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
            return json.load(response)

    def prepare(self, path, profile, client="client"):
        return self.cli(
            "preview",
            "--source",
            self.source,
            "--instance",
            self.instance.name,
            "--profile",
            profile,
            "--out",
            path,
            client=client,
        )

    def verify(self, base, target, expected_bytes, browser=None):
        def inspect(stage):
            if browser:
                browser(self, stage)

        original = self.ready("baseline")
        current = self.instance / "current"
        good = self.instance / "last-good"
        old = current.resolve(strict=True)
        project = self.project("project-create", request_id="before", name="升级前")[
            "project_id"
        ]
        inspect("baseline")
        stale = self.work / "stale.json"
        self.prepare(stale, base["sha256"])

        # 仅在演练副本上发布第二份已验证的历史索引，不改交接介质。
        (self.work / "next.json").replace(self.source / "index.json")
        self.cli(
            "apply", "--preview", stale, "--operation", "outdated", error="重新预览"
        )
        historical = self.work / "historical.json"
        pinned = self.prepare(historical, base["sha256"])
        require(
            not pinned["preview"]["changes"] and not pinned["cache"]["bytes"],
            "历史目标错误地跟随最新组合",
        )
        preview = self.work / "preview.json"
        doc = self.prepare(preview, target["sha256"])
        require(
            current.resolve() == good.resolve() == old
            and self.distro("status")["pid"] == original["pid"],
            "预览改变运行状态",
        )
        require(
            doc["preview"]["baseline"]["profile"]["sha256"] == base["sha256"],
            "预览基线错误",
        )
        recovery = doc["preview"]["rollback"]
        require(
            doc["preview"]["changed_archive_bytes"] == expected_bytes,
            "变化字节数不符",
        )
        changes = doc["preview"]["changes"]
        for client, side in (("client", "after"), ("new-only", "before")):
            path = preview
            if client == "new-only":
                self.sync(client)
                path = self.work / "backfill.json"
                doc = self.prepare(path, target["sha256"], client)
            expected = {row[side]["sha256"] for row in changes if row[side]}
            require(
                {r["sha256"] for r in doc["cache"]["missing"]} == expected,
                "缺件估算不符",
            )
            copied = self.record(
                client + "-fetch", self.cli("fetch", "--preview", path, client=client)
            )["transfer"]
            require(
                copied["network_bytes"] == 0
                and set(copied["fetched"]) == expected
                and copied["archive_bytes"] == doc["cache"]["bytes"],
                "补齐归档不符",
            )
            if side == "after":
                require(
                    copied["archive_bytes"] == doc["preview"]["changed_archive_bytes"],
                    "升级字节不符",
                )

        def apply(op, state, path=preview):
            result = self.record(
                op + "-" + state,
                self.cli("apply", "--preview", path, "--operation", op),
            )
            require(
                result["state"] == state
                and not result.get("transfer", {}).get("archive_bytes"),
                "操作状态或重复传输异常",
            )

        def update(op, *args):
            result = self.distro("local-update", "--operation", op, *args)
            return self.record(op + "-" + result["state"], result)["state"]

        def check_data():
            items = self.project("project-list")["items"]
            require([item["project_id"] for item in items] == [project], "项目数据变化")

        apply("defer", "before-stop")
        self.cli(
            "apply", "--preview", historical, "--operation", "defer", error="重新预览"
        )
        check_data()
        require(update("defer", "--recover") == "cancelled", "取消失败")
        for op in ("restore", "upgrade"):
            apply(op, "before-stop")
            check_data()
            self.distro("stop")
            apply(op, "switched")
            require(
                current.resolve() != old
                and good.resolve() == old
                and sha(current / "runtime-plan.json") == target["plan_sha256"],
                "切换指针错误",
            )
            if op == "restore":
                if recovery == "verify-data":
                    self.ready("compatible")
                    check_data()
                    inspect("compatible")
                    self.distro("stop")
                require(
                    update(op, "--recover") == "restored" and current.resolve() == old,
                    "恢复失败",
                )
                check_data()
                inspect("restored")
        self.ready("candidate")
        check_data()
        inspect("candidate")
        require(
            update("upgrade") == "validating" and good.resolve() == old, "验证前已确认"
        )
        if recovery == "manual-after-start":
            self.distro("stop")
            self.run(
                "ghrah_toolchain",
                "distro",
                "local-update",
                self.instance.name,
                "--operation",
                "upgrade",
                "--recover",
                error="无法证明",
            )
            require(
                update("upgrade") == "manual"
                and current.resolve() != old
                and good.resolve() == old,
                "未保留候选与旧代",
            )
            self.ready("resumed", "--version", current.resolve().name)
            check_data()
            inspect("resumed")
        require(
            update("upgrade", "--confirm") == "confirmed"
            and good.resolve() == current.resolve(),
            "确认失败",
        )
        apply("upgrade", "confirmed")
        if browser:
            self.distro("stop")
            self.ready("restarted")
            check_data()
            inspect("restarted")
        self.cli(
            "apply", "--preview", preview, "--operation", "stale", error="安装代变化"
        )
        final = self.work / "again.json"
        self.prepare(final, target["sha256"])
        apply("again", "unchanged", final)
        self.record(
            "verified",
            {
                "project_id": project,
                "previous": old.name,
                "current": current.resolve().name,
                "last_good": good.resolve().name,
            },
        )


class BundledTrial(Trial):
    """用系统随附入口安装基线和重启已确认的候选，所有状态都在新目录下。"""

    def __init__(self, work, handoff, media):
        work.mkdir()
        parent = work / "ghrah-observer-desktop"
        parent.mkdir()
        super().__init__(parent / "state", handoff)
        self.instance = self.instance.with_name("desktop")
        self.media = media
        self.env.update(
            XDG_DATA_HOME=str(work),
            UV_PYTHON_INSTALL_DIR=str(media / "python"),
            UV_PYTHON_PREFERENCE="only-managed",
            UV_FIND_LINKS=(media / "wheels").as_uri(),
        )

    def bundled(self, action):
        result = subprocess.run(
            [self.media / "bin/python", "-IB", self.media / "runtime.py", action],
            env=self.env,
            stdout=subprocess.PIPE,
            check=True,
            timeout=180,
        )
        return json.loads(result.stdout)["data"]

    def install_baseline(self, base):
        require(
            sha(self.media / "release/runtime-plan.json") == base["plan_sha256"],
            "整包与基线不符",
        )
        self.record("media-install", self.bundled("install"))
        require(
            sha(self.instance / "current/runtime-plan.json") == base["plan_sha256"],
            "整包安装代不符",
        )

    def ready(self, name, *args):
        if name in ("baseline", "restarted"):
            return self.record(name, self.bundled("open"))
        return super().ready(name, *args)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--handoff", type=Path, required=True)
    parser.add_argument("--source", choices=CASES, required=True)
    parser.add_argument(
        "--playwright",
        type=Path,
        help="启用真实界面验收，指定 @playwright/test 模块目录",
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--media", type=Path, help="使用匹配的 Linux 桌面整包安装基线并重启"
    )
    args = parser.parse_args()
    handoff = args.handoff.resolve(strict=True)
    source = handoff / args.source
    info = describe(source)
    target, base = info["releases"]
    fixtures = json.loads(SAMPLES.read_bytes())
    old, new, expected_bytes = CASES[args.source]
    if "source_sha256" in fixtures[new]:
        require(
            info["index_sha256"] == fixtures[new]["source_sha256"], "累计索引与样本不符"
        )
    for row, key in zip((base, target), (old, new), strict=True):
        require(
            row["plan_sha256"] == fixtures[key]["plan_sha256"], "运行计划与演练样本不符"
        )
    require(info["default"] == target["sha256"], "交接源需要两代可用组合")
    require(not args.out.resolve().is_relative_to(handoff), "验收目录应在交接目录外")
    browser = None
    if args.playwright:
        from tests.desktop_browser import Browser

        browser = Browser(args.playwright.resolve(strict=True), args.source)
    if args.media:
        require(old == "desktop-base", "该样本与桌面整包不匹配")
        trial = BundledTrial(
            args.out.resolve(), handoff, args.media.resolve(strict=True)
        )
    else:
        trial = Trial(args.out.resolve(), handoff)
    trial.install(source, info)
    try:
        trial.verify(base, target, expected_bytes, browser)
    finally:
        trial.distro("stop")


if __name__ == "__main__":
    main()
