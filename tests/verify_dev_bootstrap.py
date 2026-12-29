# SPDX-License-Identifier: Apache-2.0
"""从空 HOME 联网安装，再用新终端的用户命令改动并升级设置双包。"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fresh(home, cwd, *args, capture=False):
    return subprocess.run(
        args,
        cwd=cwd,
        env={
            "HOME": str(home),
            "PATH": str(home / ".local/bin") + os.pathsep + os.defpath,
            "LANG": "C.UTF-8",
        },
        stdout=subprocess.PIPE if capture else sys.stderr,
        text=True,
        check=True,
    ).stdout


def run(home, component):
    def command(*args):
        receipt = json.loads(
            fresh(home, component, "ghrah-dev", *args, "--json", capture=True)
        )
        require(receipt["scope"] == "env", "命令域不符")
        return receipt["data"]

    root = home / ".local/share/ghrah/dev/default"
    initial = command("status")
    require(
        initial["root"] == str(root) and initial["state"] == "stopped",
        "需要首次安装的独立桌面",
    )
    report = json.loads((root / "sources/project/build-report.json").read_bytes())
    commit = fresh(home, component, "git", "rev-parse", "HEAD", capture=True).strip()
    require(
        commit == report["sources"]["ghrah-agentconf-client"],
        "组件主线已推进，请重新验收",
    )
    require(
        not fresh(home, component, "git", "status", "--porcelain", capture=True),
        "需要干净的临时检出",
    )
    web = component / "web/src/provider-settings.ts"
    old = web.read_text(encoding="utf-8")
    require("添加供应商" in old, "设置页文案已变化")
    web.write_text(
        old.replace("添加供应商", "添加供应商（开发验收）"), encoding="utf-8"
    )
    service = component / "src/ghrah_agentconf_client/__main__.py"
    with service.open("a", encoding="utf-8") as stream:
        stream.write('\nDEPLOY_SAMPLE = "cold-start"\n')
    expected = {"agentconf-settings-web", "ghrah-agentconf-client"}
    planned = command("deploy", "--dry-run")
    require(set(planned["publication"]["members"]) == expected, "没有识别两个同仓输出")
    try:
        before = command("start")
        update = command("deploy")
        require(update["publication"]["status"] == "published", "没有向开发源发布")
        require(update["update"]["status"] == "updated", "没有切换安装代")
        require(
            before["generation"] != update["generation"]
            and before["pid"] != update["pid"],
            "没有重启",
        )
        members = update["update"]["members"]
        require(
            set(members) == expected
            and all(
                row["after"].get("development_revision") == 1
                for row in members.values()
            ),
            "双包升级结果不符",
        )
        selected = update["publication"]["profile"]
        require(selected == update["update"]["profile"], "没有安装本次发布的精确组合")
        opener = build_opener(ProxyHandler({}))
        url = update["desktop"]
        require(url.startswith("http://127.0.0.1:"), "需要回环地址")
        with opener.open(url, timeout=15) as response:
            require(response.status == 200, "桌面不可用")
        for route in ("status", "provider-list", "mcp-server-list"):
            req = Request(
                url.removesuffix("/desktop") + "/api/agentconf/" + route,
                b"{}",
                {"Content-Type": "application/json"},
            )
            with opener.open(req, timeout=15) as response:
                require(
                    response.status == 200 and isinstance(json.load(response), dict),
                    "设置服务不可用",
                )
        repeat = command("deploy")
        require(
            repeat["publication"]["status"] == repeat["update"]["status"] == "unchanged"
            and repeat["pid"] == update["pid"],
            "重复部署改变了源或重启了桌面",
        )
        return {
            "commit": report["commit"],
            "sources": report["sources"],
            "target": report["target"],
            "baseline": report["profile_sha256"],
            "packages": len(report["verified"]["packages"]),
            "wheels": len(list((root / "wheels").glob("*.whl"))),
            "before": before["generation"],
            "after": update["generation"],
            "members": members,
            "profile": selected,
            "repeat": repeat["update"]["status"],
            "desktop": 200,
            "agentconf": 200,
        }
    finally:
        command("stop")


def verify(kit):
    with tempfile.TemporaryDirectory(prefix="ghrah-fresh-") as tmp:
        folder = Path(tmp)
        home = folder / "user"
        home.mkdir(mode=0o700)
        component = folder / "component"
        fresh(home, home, sys.executable, "-IS", kit)
        fresh(
            home,
            home,
            "git",
            "clone",
            "--depth=1",
            "--branch",
            "main",
            "https://github.com/ghrah-org/ghrah-agentconf-client.git",
            component,
        )
        result = run(home, component)
        result["kit_sha256"] = hashlib.sha256(kit.read_bytes()).hexdigest()
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kit", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.kit.resolve(strict=True)), indent=2))
