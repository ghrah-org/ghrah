# SPDX-License-Identifier: Apache-2.0
"""只用验收实例安装的 SDK 复核测试数据。模型发现只替换上游读取。"""

import json
import sys
from pathlib import Path
from unittest.mock import patch

from agentconf import AgentsConfig
from agentconf.models.secure import reveal


def require(condition):
    if not condition:
        raise ValueError("设置库与虚构样本不符")


def upstream(host, path, headers, deadline):
    require(host == "api.deepseek.com" and path == "/models")
    require(headers["Authorization"] == "Bearer local-discovery-fixture")
    return {"data": [{"id": "deepseek-chat"}, {"id": "fixture-model"}]}


def check(db, added):
    with AgentsConfig(db, read_only=True) as client:
        provider = client.get_provider("原有连接")
        endpoint = client.get_model_endpoint("旧模型")
        identity = client.get_mcp_provider("旧工具身份")
        server = client.get_mcp_server("旧 MCP 服务")
        require(reveal(provider.api_key) == "local-provider-fixture")
        require(reveal(provider.base_url) == "https://model.invalid/v1")
        require(endpoint.provider_id == provider.id and endpoint.model_name == "demo")
        require(reveal(identity.api_key) == "local-mcp-fixture")
        require(reveal(server.settings.headers) == {"X-Test": "local-header-fixture"})
        require(reveal(server.settings.url) == "https://tool.invalid/mcp")
        require(server.auth.provider_id == identity.id)
        if added:
            new = client.get_provider("DeepSeek")
            require(reveal(new.api_key) == "local-discovery-fixture")
            require(reveal(new.base_url) == "https://api.deepseek.com")
        return [item.id for item in (provider, endpoint, identity, server)]


if __name__ == "__main__":
    db = Path(AgentsConfig.DEFAULT_DB_PATH).expanduser().resolve(strict=True)
    require(db.is_relative_to(Path(sys.argv[1]).resolve(strict=True) / "home"))
    if sys.argv[2] == "discover":
        from ghrah_agentconf_client.model_config import ModelConfig

        with patch("ghrah_agentconf_client.discovery._read", upstream):
            print(
                json.dumps(
                    ModelConfig(db)
                    .invoke("provider_discover", json.load(sys.stdin))
                    .value
                )
            )
    else:
        print(json.dumps(check(db, sys.argv[2] == "added")))
