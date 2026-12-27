"""验证冷启动错误保留及诊断字段限制。"""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from verify_linux import desktop, diagnostics


class SessionTests(unittest.TestCase):
    def test_failure_keeps_primary_error_and_limits_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            instance = data / "ghrah-observer-desktop/state/instances/desktop"
            log = instance / "logs/session.log"
            log.parent.mkdir(parents=True)
            (instance / "current").mkdir()
            (instance / "current/runtime-plan.json").write_text(
                json.dumps({"services": {"observer": {}, "subject": {}}})
            )
            log.write_text(
                "private log\n"
                + json.dumps(
                    {
                        "event": "failed",
                        "phase": "boot",
                        "kernel_exit_code": 1,
                        "error": "observer 启动失败 [Errno 98] private detail",
                        "credential": "private key",
                    }
                )
            )
            run = Mock(
                side_effect=[
                    RuntimeError("open failed"),
                    json.dumps({"data": {"state": "failed", "log": str(log)}}),
                    RuntimeError("stop failed"),
                ]
            )
            with self.assertRaisesRegex(RuntimeError, "open failed") as raised:
                with desktop(run, data, data):
                    self.fail()
            notes = " ".join(raised.exception.__notes__)
            for value in (
                "observer",
                "boot",
                "Errno 98",
                "kernel_exit_code",
                "停机复核失败",
            ):
                self.assertIn(value, notes)
            for value in ("private", "subject", str(log)):
                self.assertNotIn(value, notes)

    def test_shutdown_list_does_not_identify_failed_services(self):
        with tempfile.TemporaryDirectory() as folder:
            instance = Path(folder)
            (instance / "current").mkdir()
            (instance / "current/runtime-plan.json").write_text(
                json.dumps(
                    {
                        "services": {
                            "core-abilities": {},
                            "agentconf-client": {},
                            "names": {},
                        }
                    }
                )
            )
            error = "回复等待到期，不能据此判定端点失效，Manager 已停止 ['agentconf-client', 'names']"
            result = diagnostics(instance, {"error": error})
            self.assertEqual(result["services"], [])
            self.assertEqual(result["codes"], ["RPC_TIMEOUT"])
            result = diagnostics(
                instance, {"error": "core-abilities 启动失败 RPC_TIMEOUT：" + error}
            )
            self.assertEqual(result["services"], ["core-abilities"])
            self.assertEqual(result["codes"], ["RPC_TIMEOUT"])

    def test_stop_failure_still_fails_healthy_session(self):
        run = Mock(side_effect=['{"data":{}}', RuntimeError("stop failed")])
        with self.assertRaisesRegex(RuntimeError, "stop failed"):
            with desktop(run, Path("."), Path(".")):
                pass
