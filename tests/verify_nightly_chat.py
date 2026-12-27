"""在一次性 Linux 桌面实例中，经 Observer 验证首轮项目对话。"""

import json
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

QUESTION = "九夏日构建首聊"
REPLY = "已收到日构建消息"


class Model(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if (
            self.path != "/v1/chat/completions"
            or request.get("model") != "nightly"
            or not any(
                msg["role"] == "user" and QUESTION in str(msg["content"])
                for msg in request["messages"]
            )
        ):
            self.send_error(400)
            return
        message = {"role": "assistant", "content": REPLY}
        body = json.dumps(
            {
                "id": "nightly",
                "object": "chat.completion",
                "created": 1,
                "model": "nightly",
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def chat(observer, model):
    opener = build_opener(ProxyHandler({}))

    def call(action, **data):
        request = Request(
            observer + "/api/" + action,
            json.dumps(data).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with opener.open(request, timeout=15) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"{action} HTTP {exc.code} {exc.read(500)!r}") from exc

    call(
        "agentconf/provider-create",
        config={
            "name": "nightly",
            "provider_type": "openai",
            "base_url": model,
        },
    )
    call(
        "agentconf/endpoint-create",
        config={
            "name": "nightly",
            "provider_name": "nightly",
            "model_name": "nightly",
            "api_format": "openai.chat_completions",
        },
    )
    project = call(
        "subject/project/project-create", name="日构建", request_id="project"
    )
    scope = {"project_id": project["project_id"]}
    template = call(
        "subject/agent-templates/create",
        request_id="template",
        config={
            "metadata": {"namespace": "nightly", "name": "chat"},
            "model": {"endpoint_name": "nightly"},
            "available_members": [
                {
                    "namespace": "ghrah",
                    "name": "core",
                    "member": "ghrah.core.conversation",
                    "type": "operation",
                    "version": "0.1.0",
                    "ability_type": "external",
                }
            ],
        },
    )
    agent = call(
        "subject/project/project-agent-create",
        **scope,
        request_id="agent",
        name="验收助手",
        template_id=template["template_id"],
        template_revision=1,
        abilities=[
            {
                "package": "ghrah.core",
                "version": "0.1.0",
                "member": "conversation",
                "kind": "operation",
            }
        ],
    )
    room = call("subject/project/room-create", **scope, name="首聊", request_id="room")
    target = {**scope, "agent_id": agent["agent_id"]}
    room_id = room["room_id"]
    call(
        "subject/project/room-member-add",
        **target,
        room_id=room_id,
        expected_revision=0,
    )
    call("subject/project/project-agent-start", **target)
    result = call(
        "project-room/messages",
        **target,
        room_id=room_id,
        client_request_id="first",
        text=QUESTION,
    )
    (delivery,) = result["deliveries"]
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        history = call("project-room/transcript", **scope, room_id=room_id)
        for turn in history["turns"]:
            if turn["delivery_id"] == delivery["delivery_id"]:
                if (
                    turn["state"] == "completed"
                    and (turn.get("reply") or {}).get("text") == REPLY
                ):
                    print("项目首聊通过")
                    return
                if turn["state"] == "failed":
                    raise RuntimeError(f"首聊失败 {turn.get('error')}")
        time.sleep(0.25)
    raise TimeoutError("等待首聊回复超时")


def verify(installer, home):
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(home),
        "XDG_DATA_HOME": str(home / "data"),
    }

    def run(*args):
        return subprocess.check_output(args, cwd=home, env=env, timeout=210)

    run(installer, "--install-only")
    (launcher,) = (home / "data/ghrah-observer-desktop").glob("*/ghrah-desktop")
    root = launcher.parent
    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            status = json.loads(
                run(root / "bin/python", "-I", "-B", root / "runtime.py", "open")
            )
            chat(
                status["data"]["addresses"]["observer"],
                f"http://127.0.0.1:{server.server_port}/v1",
            )
        finally:
            server.shutdown()
            thread.join()
            if json.loads(run(launcher, "--stop"))["data"]["state"] != "stopped":
                raise RuntimeError("桌面实例未停止")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        verify(Path(sys.argv[1]).resolve(strict=True), Path(temp))
