"""Agent 端点配置与连通性自测：环境变量兜底、部分更新、自测结果的成败两条路径。

用例默认清空三个 `AGENT_*` 环境变量：本机可能真的注入了它们（
`~/.config/trading/agent.env`），不清就会让「默认值」随机器而变。
"""

from __future__ import annotations

import httpx
import pytest

from app.agent import (
    AgentConfig,
    AgentTestResult,
    chat_completion,
    load_agent_config,
    save_agent_config,
)
from app.agent import (
    test_connection as agent_test_connection,
)
from app.config import get_settings
from app.core import ValidationError

OK_BODY = {"choices": [{"message": {"content": "  OK  "}}]}
MESSAGES = [{"role": "user", "content": "ping"}]
#: 用例里的假密钥：只用来断言「不出现在结果里」，与真实凭据无关。
FAKE_KEY = "agent-fake-key-5c1t9h"


@pytest.fixture(autouse=True)
def _clean_agent_environment(monkeypatch: pytest.MonkeyPatch):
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


def test_config_falls_back_to_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """设置文档里还没配地址与模型时，用环境变量里的值；密钥只来自环境变量。"""

    monkeypatch.setenv("AGENT_BASE_URL", "https://models.example.invalid/v1")
    monkeypatch.setenv("AGENT_MODEL", "example/model")
    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()

    config = load_agent_config()

    assert isinstance(config, AgentConfig)
    assert config.base_url == "https://models.example.invalid/v1"
    assert config.model == "example/model"
    assert config.api_key_configured is True
    # 未写入过的分组按默认值：并发 8、超时 60 秒、重试 2 次。
    assert config.max_concurrency == 8
    assert config.timeout_seconds == 60.0
    assert config.max_retries == 2


def test_saved_values_win_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """库里存过就按库里的：环境变量只是兜底，改设置不需要重启进程。"""

    monkeypatch.setenv("AGENT_BASE_URL", "https://env.example.invalid/v1")
    monkeypatch.setenv("AGENT_MODEL", "env/model")
    get_settings.cache_clear()

    save_agent_config(base_url="https://saved.example.invalid/v1", model="saved/model")

    config = load_agent_config()
    assert config.base_url == "https://saved.example.invalid/v1"
    assert config.model == "saved/model"


def test_saving_only_the_model_keeps_everything_else() -> None:
    """部分更新只改提交的字段：地址、并发、超时都保持原值。"""

    save_agent_config(base_url="https://saved.example.invalid/v1", max_concurrency=4)
    config = save_agent_config(model="next/model")

    assert config.model == "next/model"
    assert config.base_url == "https://saved.example.invalid/v1"
    assert config.max_concurrency == 4
    assert config.timeout_seconds == 60.0


def test_base_url_is_normalized_and_must_be_http() -> None:
    """尾部斜杠存进去之前就削掉；不是 http(s) 完整地址的返回 400 那一类错误。"""

    assert save_agent_config(base_url="https://saved.example.invalid/v1/").base_url == (
        "https://saved.example.invalid/v1"
    )

    with pytest.raises(ValidationError):
        save_agent_config(base_url="ftp://saved.example.invalid")
    with pytest.raises(ValidationError):
        save_agent_config(base_url="saved.example.invalid")


def test_empty_update_is_rejected() -> None:
    """一个字段都没提交时明确报错，不静默成功。"""

    with pytest.raises(ValidationError):
        save_agent_config()


def test_connection_reports_success_with_model_and_elapsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """自测成功：返回成功标志、模型名、耗时与截断后的回复。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    save_agent_config(base_url="https://models.example.invalid/v1", model="group/flash")
    result = agent_test_connection(transport=_transport(httpx.Response(200, json=OK_BODY)))

    assert isinstance(result, AgentTestResult)
    assert result.ok is True
    assert result.model == "group/flash"
    assert result.elapsed_ms >= 0
    assert result.reply == "OK"
    assert result.error is None


def test_connection_reports_failure_without_leaking_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """自测失败：`error` 是可读原因，且不含密钥片段。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    save_agent_config(base_url="https://models.example.invalid/v1", model="group/flash")

    result = agent_test_connection(
        transport=_transport(httpx.Response(401, json={"error": {"message": "nope"}}))
    )

    assert result.ok is False
    assert result.error is not None
    assert "认证失败" in result.error
    assert FAKE_KEY not in result.error


def test_chat_completion_uses_saved_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    """`chat_completion` 是给后续节点用的入口：按已保存配置发一次请求。"""

    monkeypatch.setenv("AGENT_API_KEY", FAKE_KEY)
    get_settings.cache_clear()
    save_agent_config(base_url="https://models.example.invalid/v1", model="group/flash")

    assert chat_completion(MESSAGES, transport=_transport(httpx.Response(200, json=OK_BODY))) == (
        "  OK  "
    )
