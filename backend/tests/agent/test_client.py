"""Agent 客户端：重试边界、错误文案与「密钥永不外泄」。

这里只驱动 `OpenAiCompatibleProvider`，用 `httpx.MockTransport` 造上游响应，不发真实
请求。断言的是「请求发了几次」「等了多久」「错误消息里有没有密钥」，不是「能连上」——
真实连通性由设置页的测试按钮与它背后的端点负责。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.agent import AgentChatError, OpenAiCompatibleProvider

#: 测试用假密钥：长度超过替换阈值（8），并带一个能在文本里搜到的独特片段。
API_KEY = "agent-test-key-5c1t9h"
OK_BODY = {"choices": [{"message": {"content": "OK"}}]}
MESSAGES = [{"role": "user", "content": "ping"}]


class Recorder:
    """按顺序返回预设结果，并记录每次请求与每次退避等待。"""

    def __init__(self, *outcomes: httpx.Response | Exception) -> None:
        self._outcomes = list(outcomes)
        self.requests: list[httpx.Request] = []
        self.delays: list[float] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        outcome = self._outcomes.pop(0) if len(self._outcomes) > 1 else self._outcomes[0]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def sleep(self, seconds: float) -> None:
        self.delays.append(seconds)

    def provider(self, *, api_key: str | None = API_KEY, **kwargs: Any):
        return OpenAiCompatibleProvider(
            base_url="https://models.test/v1",
            model="test-model",
            api_key=api_key,
            transport=httpx.MockTransport(self.handler),
            sleep=self.sleep,
            **kwargs,  # type: ignore[arg-type]
        )


def test_429_twice_then_success_returns_reply_and_backs_off() -> None:
    """429 连撞两次后成功：一共三次请求，退避按底数翻倍。"""

    recorder = Recorder(
        httpx.Response(429, json={"error": {"message": "slow down"}}),
        httpx.Response(429, json={"error": {"message": "slow down"}}),
        httpx.Response(200, json=OK_BODY),
    )

    assert recorder.provider().chat(MESSAGES) == "OK"

    assert len(recorder.requests) == 3
    # 底数 0.5 秒，第二次翻倍；上限 8 秒不参与这条路径。
    assert recorder.delays == [0.5, 1.0]


def test_5xx_exhausts_retries_and_reports_attempt_count() -> None:
    """503 一直不恢复：重试次数用尽后报「已尝试 N 次」，不会无限重试。"""

    recorder = Recorder(httpx.Response(503, json={"detail": "upstream down"}))

    with pytest.raises(AgentChatError) as raised:
        recorder.provider(max_retries=2).chat(MESSAGES)

    assert len(recorder.requests) == 3
    assert "已尝试 3 次" in str(raised.value)
    assert "503" in str(raised.value)


def test_401_is_not_retried_and_says_authentication_failed() -> None:
    """401 是永久错误：只发一次请求，文案只说「认证失败」。"""

    recorder = Recorder(httpx.Response(401, json={"error": {"message": "invalid token"}}))

    with pytest.raises(AgentChatError) as raised:
        recorder.provider().chat(MESSAGES)

    assert len(recorder.requests) == 1
    assert recorder.delays == []
    assert "认证失败" in str(raised.value)
    assert API_KEY not in str(raised.value)


def test_timeout_is_not_retried() -> None:
    """超时不重试：一次 60 秒的超时乘三次会把设置页挂满三分钟。"""

    recorder = Recorder(httpx.ReadTimeout("timed out"))

    with pytest.raises(AgentChatError) as raised:
        recorder.provider().chat(MESSAGES, timeout=7)

    assert len(recorder.requests) == 1
    assert recorder.delays == []
    assert "超时" in str(raised.value)
    assert "7" in str(raised.value)


def test_missing_key_fails_before_any_request() -> None:
    """没有密钥时连请求都不发：发一次必然 401 的请求只会浪费上游配额。"""

    recorder = Recorder(httpx.Response(200, json=OK_BODY))

    with pytest.raises(AgentChatError) as raised:
        recorder.provider(api_key=None).chat(MESSAGES)

    assert recorder.requests == []
    assert "AGENT_API_KEY" in str(raised.value)


def test_key_echoed_by_upstream_is_redacted_from_error() -> None:
    """上游把请求头原样回显时，错误消息里的密钥必须被抹掉。"""

    echo = httpx.Response(
        400,
        json={"error": {"message": f"bad request for Authorization: Bearer {API_KEY}"}},
    )
    recorder = Recorder(echo)

    with pytest.raises(AgentChatError) as raised:
        recorder.provider().chat(MESSAGES)

    assert len(recorder.requests) == 1
    assert API_KEY not in str(raised.value)
    assert "400" in str(raised.value)


def test_retryable_backoff_is_capped() -> None:
    """退避等待有上限：次数可配，单次等待不能无限翻倍。"""

    recorder = Recorder(httpx.Response(429, json={"error": {"message": "slow down"}}))

    with pytest.raises(AgentChatError):
        recorder.provider(max_retries=4, retry_backoff_seconds=3.0).chat(MESSAGES)

    assert recorder.delays == [3.0, 6.0, 8.0, 8.0]


def test_request_carries_model_messages_and_optional_fields() -> None:
    """请求体只带契约字段：给了 temperature / max_tokens 才带上它们。"""

    recorder = Recorder(httpx.Response(200, json=OK_BODY))
    provider = recorder.provider()

    provider.chat(MESSAGES, temperature=0.2, max_tokens=64)

    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request.url.path == "/v1/chat/completions"
    assert request.headers["Authorization"] == f"Bearer {API_KEY}"
    body = request.read().decode()
    assert '"model":"test-model"' in body
    assert '"messages":[{"role":"user","content":"ping"}]' in body
    assert '"temperature":0.2' in body
    assert '"max_tokens":64' in body

    provider.chat(MESSAGES)
    plain = recorder.requests[1].read().decode()
    assert '"temperature"' not in plain
    assert '"max_tokens"' not in plain


def test_reply_without_choices_is_reported_as_unreadable() -> None:
    """形状不对时给一句可读原因，不回显整段响应体。"""

    recorder = Recorder(httpx.Response(200, json={"choices": []}))

    with pytest.raises(AgentChatError) as raised:
        recorder.provider().chat(MESSAGES)

    assert "没有可用的回复内容" in str(raised.value)
