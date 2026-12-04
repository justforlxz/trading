"""Agent 端点接口：配置读写、地址校验、连通性自测与「密钥到处都看不到」。

密钥只在环境变量里：响应体、错误说明、`settings` 表与日志里都不允许出现它。因此
几个用例除了断言正常返回，还会把响应原文、整张设置表和捕获到的日志一起搜一遍。
"""

from __future__ import annotations

import logging

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.agent import test_connection as agent_test_connection
from app.config import get_settings
from app.db import session_scope

#: 用例里的假密钥：只用来断言「不出现在任何地方」，与真实凭据无关。
FAKE_KEY = "agent" + "-fake-key-" + "7d2b8e"
BASE_URL = "https://models.example.invalid/v1"
OK_BODY = {"choices": [{"message": {"content": "OK"}}]}


@pytest.fixture(autouse=True)
def _clean_agent_environment(monkeypatch: pytest.MonkeyPatch):
    """隔离本机可能真实注入的 `AGENT_*`；需要时用例自己设置。"""

    for name in ("AGENT_BASE_URL", "AGENT_MODEL", "AGENT_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _transport(*responses: httpx.Response | Exception) -> httpx.MockTransport:
    pending = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        outcome = pending.pop(0) if len(pending) > 1 else pending[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    return httpx.MockTransport(handler)


def _settings_table_text() -> str:
    """整张 `settings` 表的原始文本：密钥若被落库，一定在这里出现。"""

    with session_scope() as session:
        rows = session.execute(text("SELECT * FROM settings")).all()
    return repr(rows)


def test_get_returns_config_but_never_the_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2：地址、模型、并发、超时与「是否已配置」，响应体里没有密钥。"""

    monkeypatch.setenv("AGENT_BASE_URL", BASE_URL)
    monkeypatch.setenv("AGENT_MODEL", "example/model")
    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()

    response = client.get("/api/agent-config")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "base_url",
        "model",
        "max_concurrency",
        "timeout_seconds",
        "max_retries",
        "retry_backoff_seconds",
        "batch_bar_limit",
        "api_key_configured",
    }
    assert body["base_url"] == BASE_URL
    assert body["model"] == "example/model"
    assert body["max_concurrency"] == 8
    assert body["timeout_seconds"] == 60.0
    assert body["max_retries"] == 2
    assert body["batch_bar_limit"] == 500
    assert body["api_key_configured"] is True
    assert FAKE_KEY not in response.text


def test_get_reports_when_key_is_not_configured(client: TestClient) -> None:
    """没有密钥时只是 `api_key_configured: false`，不是 500。"""

    body = client.get("/api/agent-config").json()

    assert body["api_key_configured"] is False


def test_put_updates_the_model_and_get_reads_it_back(client: TestClient) -> None:
    """AC3：PUT 改模型名后 GET 读回一致，其余字段不动。"""

    put = client.put("/api/agent-config", json={"model": "group/pro"})
    assert put.status_code == 200
    assert put.json()["model"] == "group/pro"

    body = client.get("/api/agent-config").json()
    assert body["model"] == "group/pro"
    assert body["base_url"] == ""
    assert body["max_concurrency"] == 8
    assert body["timeout_seconds"] == 60.0


def test_put_accepts_every_configurable_field(client: TestClient) -> None:
    """并发、超时与重试参数都能改：不写死在代码里。"""

    response = client.put(
        "/api/agent-config",
        json={
            "base_url": BASE_URL + "/",
            "model": "group/pro",
            "max_concurrency": 4,
            "timeout_seconds": 30.5,
            "max_retries": 1,
            "retry_backoff_seconds": 1.5,
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["base_url"] == BASE_URL  # 尾部斜杠写入时去掉
    assert body["max_concurrency"] == 4
    assert body["timeout_seconds"] == 30.5
    assert body["max_retries"] == 1
    assert body["retry_backoff_seconds"] == 1.5


@pytest.mark.parametrize("value", ["ftp://models.example.invalid", "models.example.invalid", "/v1"])
def test_put_rejects_an_invalid_base_url(client: TestClient, value: str) -> None:
    """AC3：地址填非法值返回 400，并说明要什么形状。"""

    response = client.put("/api/agent-config", json={"base_url": value})

    assert response.status_code == 400
    assert "http" in response.json()["detail"]


@pytest.mark.parametrize(
    "payload",
    [
        {"max_concurrency": 0},
        {"max_concurrency": 33},
        {"timeout_seconds": 0},
        {"timeout_seconds": 601},
        {"max_retries": 6},
        {"retry_backoff_seconds": 0},
        {"unknown_field": 1},
    ],
)
def test_put_rejects_values_outside_the_agreed_ranges(
    client: TestClient, payload: dict[str, object]
) -> None:
    """区间与未知字段由契约挡住：写进库里的值一定是读侧能用的值。"""

    assert client.put("/api/agent-config", json=payload).status_code == 422


def test_put_requires_at_least_one_field(client: TestClient) -> None:
    """空请求不静默成功：设置页不该显示「已保存」而实际什么都没改。"""

    response = client.put("/api/agent-config", json={})

    assert response.status_code == 400
    assert "没有要更新的项" in response.json()["detail"]


def test_test_endpoint_reports_success_with_elapsed_and_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1（成功路径）：返回成功、实测耗时与模型名。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    client.put("/api/agent-config", json={"base_url": BASE_URL, "model": "group/flash"})
    _use_transport(monkeypatch, httpx.Response(200, json=OK_BODY))

    response = client.post("/api/agent-config/test")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["model"] == "group/flash"
    assert body["elapsed_ms"] >= 0
    assert body["reply"] == "OK"
    assert body["error"] is None


def test_test_endpoint_reports_auth_failure_without_the_key(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC1（失败路径）与 AC4：可读原因、响应与日志里都没有密钥片段。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    client.put("/api/agent-config", json={"base_url": BASE_URL, "model": "group/flash"})
    _use_transport(monkeypatch, httpx.Response(401, json={"error": {"message": "invalid token"}}))

    caplog.set_level(logging.DEBUG)
    response = client.post("/api/agent-config/test")

    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is False
    assert body["error"] is not None
    assert "认证失败" in body["error"]
    assert FAKE_KEY not in response.text
    assert FAKE_KEY not in caplog.text


def test_key_is_never_written_into_the_settings_table(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC4：`settings` 表整表搜不到密钥——它只在环境变量里。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    client.put("/api/agent-config", json={"base_url": BASE_URL, "model": "group/flash"})
    client.get("/api/agent-config")

    assert FAKE_KEY not in _settings_table_text()


def test_key_never_appears_in_responses_or_logs_of_the_read_path(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AC4：读配置与写配置的响应原文、日志都搜不到密钥。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()

    caplog.set_level(logging.DEBUG)
    get_response = client.get("/api/agent-config")
    put_response = client.put("/api/agent-config", json={"model": "group/pro"})
    test_response = client.post("/api/agent-config/test", json={})

    for response in (get_response, put_response, test_response):
        assert FAKE_KEY not in response.text
    assert FAKE_KEY not in caplog.text


def _use_transport(monkeypatch: pytest.MonkeyPatch, *responses: httpx.Response) -> None:
    """把接口层的自测入口换成本地假上游：仍然经过真实客户端与真实错误处理。"""

    transport = _transport(*responses)
    monkeypatch.setattr(
        "app.api.routes.agent.test_connection",
        lambda: agent_test_connection(transport=transport),
    )
