# SPDX-License-Identifier: Apache-2.0
"""把浏览器验收限制到隔离试验实例，按阶段核对旧配置身份。"""

import json
import os
import subprocess
from pathlib import Path

from scripts.build import require, write


class Browser:
    def __init__(self, playwright, case):
        self.playwright = playwright
        self.case = case
        self.previous = None
        self.added = None

    def __call__(self, trial, stage):
        status = trial.distro("status")
        tree = trial.instance / "current"
        require(
            status["state"] == "running"
            and status["generation"] == tree.resolve().name,
            "运行代与浏览器验收目标不符",
        )
        url = status["addresses"]["observer"]
        require(url.startswith("http://127.0.0.1:"), "只验收本机 Observer")
        env = dict(
            trial.env,
            PLAYWRIGHT_BROWSERS_PATH=os.getenv(
                "PLAYWRIGHT_BROWSERS_PATH", str(Path.home() / ".cache/ms-playwright")
            ),
        )
        script = Path(__file__).with_name("desktop_browser.mjs")
        result = subprocess.run(
            [
                "node",
                script,
                self.playwright,
                url,
                self.case,
                stage,
                tree / "env/.venv/bin/python",
                trial.work,
            ],
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            check=True,
            timeout=90,
        )
        report = json.loads(result.stdout)
        if stage == "baseline":
            self.previous = report["original"]
        require(report["original"] == self.previous, "升级或恢复时原记录发生变化")
        if stage == "candidate":
            self.added = report["added"]
        if stage in ("resumed", "restarted"):
            require(report["added"] == self.added, "重启后新记录发生变化")
        write(
            trial.work / f"browser-{stage}.json",
            {**report, "generation": status["generation"]},
        )
        print(self.case, stage, "浏览器核验通过", flush=True)
