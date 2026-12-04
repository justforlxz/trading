"""OpenAI 兼容的 chat 客户端。

只依赖 `httpx`（与交易所适配层同一个客户端库），不引入供应商 SDK。密钥放在
`Authorization: Bearer` 头里，**永不出现在地址、日志与错误信息里**：上游若把请求头
原样回显，错误消息在构造时就把密钥替换掉。

重试是**调用内部**的有界退避：429 与 5xx 最多重试 `max_retries` 次，等待按
`retry_backoff_seconds` 指数增长；其余 4xx（400/401/403/404）与超时都是永久失败，
立刻返回。超时不重试是有意的：一次超时再乘三次，设置页的「测试连接」会挂满三分钟，
而超时本身就说明对方没有在正常响应。
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import httpx

from app.core import UpstreamError

__all__ = ["AgentChatError", "ChatMessage", "OpenAiCompatibleProvider"]

#: 一次 chat 调用的消息，字段与 OpenAI 兼容接口一致（`role` / `content`）。
ChatMessage = Mapping[str, str]

#: 退避等待的上限（秒）。它是**安全边界**，不随配置变化：次数与底数可配，单次等待
#: 不能无限翻倍——否则一次网络抖动就能把调用方挂上几分钟。
MAX_BACKOFF_SECONDS = 8.0
#: 截取上游错误说明的长度上限：错误消息要能被读，不该把整段响应体塞进响应或日志。
MAX_ERROR_DETAIL_LENGTH = 200
#: 短于这个长度的「密钥」不做替换，否则会把正常文字里的字符一起抹掉。
MIN_REDACT_LENGTH = 8


class AgentChatError(UpstreamError):
    """一次 chat 调用失败。

    它是 `UpstreamError` 的一种，不是新的一类错误：模型端点也是外部依赖，进程内需要
    区分「凭据不对」与「上游暂时不通」时按本类型分派，HTTP 边界仍沿用上游故障的统一
    文案（502）。消息本身是可读原因（「认证失败」「上游返回 503，已尝试 3 次」等），
    且**永不含密钥**。

    `kind` 给落库用：决策行要区分「超时」与其它失败（`response_status` 的 `timeout` /
    `failed` 两个取值），从消息文本里猜类型不可靠，因此在抛出点就标好。
    """

    def __init__(self, message: str, *, kind: str = "failed") -> None:
        super().__init__(message)
        self.kind = kind


class OpenAiCompatibleProvider:
    """`POST {base_url}/chat/completions` 的最小客户端。

    只做「把 messages 发出去、取回第一段回复」，不构造 prompt、不解析决策：那些属于
    后续节点。`transport` 与 `sleep` 供测试注入，生产路径留空即走真实网络与真实等待。
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = (api_key or "").strip()
        self._max_retries = max_retries
        self._retry_backoff_seconds = retry_backoff_seconds
        self._transport = transport
        self._sleep = sleep

    @property
    def model(self) -> str:
        return self._model

    def chat(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: float = 60.0,
    ) -> str:
        """发一次对话请求，返回第一段回复文本。

        失败抛 `AgentChatError`，消息可直接展示给用户；密钥不会被带进去。
        """

        if not self._api_key:
            raise AgentChatError("未配置模型密钥，请设置环境变量 AGENT_API_KEY")
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        body: dict[str, Any] = {
            "model": self._model,
            "messages": [dict(message) for message in messages],
        }
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens

        attempts = max(self._max_retries, 0) + 1
        last_failure = "未知错误"
        for attempt in range(attempts):
            if attempt:
                self._sleep(self._backoff(attempt))
            response = self._post(url, headers=headers, body=body, timeout=timeout)
            if response.status_code in (401, 403):
                # 认证失败是永久错误：重试只会用同一个错密钥再撞一次，还会触发上游限流。
                raise AgentChatError("认证失败：请检查环境变量 AGENT_API_KEY")
            if response.status_code == 429 or response.status_code >= 500:
                last_failure = f"上游返回 {response.status_code}"
                continue
            if response.status_code >= 400:
                raise AgentChatError(self._reason(response))
            return self._content(response)
        raise AgentChatError(f"{last_failure}，已尝试 {attempts} 次")

    def _backoff(self, attempt: int) -> float:
        """第 `attempt` 次重试前的等待：底数按 2 的幂增长，封顶 `MAX_BACKOFF_SECONDS`。"""

        return min(self._retry_backoff_seconds * 2 ** (attempt - 1), MAX_BACKOFF_SECONDS)

    def _post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: Mapping[str, Any],
        timeout: float,
    ) -> httpx.Response:
        """发一次请求；网络错误与超时都翻译成 `AgentChatError`（不重试）。"""

        try:
            with httpx.Client(
                timeout=httpx.Timeout(timeout),
                transport=self._transport,
            ) as client:
                return client.post(url, json=dict(body), headers=dict(headers))
        except httpx.TimeoutException:
            raise AgentChatError(f"请求超时（{timeout:g} 秒）", kind="timeout") from None
        except httpx.HTTPError as exc:
            # 不把异常原文直接抛给用户：它带着接口地址，读的人据此做不了任何事。
            raise AgentChatError(self._redact(f"网络错误：{type(exc).__name__}")) from None

    def _content(self, response: httpx.Response) -> str:
        """取第一段回复；形状不对时给一句可读原因，不回显整段响应体。"""

        try:
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            raise AgentChatError("上游返回里没有可用的回复内容") from None
        if not isinstance(content, str) or not content.strip():
            raise AgentChatError("上游返回了空回复")
        return content

    def _reason(self, response: httpx.Response) -> str:
        """4xx 的可读原因：状态码 + 上游说明（截断并抹掉密钥）。"""

        detail = ""
        try:
            payload = response.json()
        except ValueError:
            payload = None
        if isinstance(payload, Mapping):
            detail = self._text_of(payload)
        if not detail:
            detail = response.text
        # 先抹密钥再截断：反过来的话，密钥正好跨过截断边界时只会剩一截片段，替换不命中。
        detail = self._redact(" ".join(detail.split()))
        reason = f"上游返回 {response.status_code}"
        message = f"{reason}：{detail}" if detail else reason
        return message[:MAX_ERROR_DETAIL_LENGTH]

    @staticmethod
    def _text_of(payload: Mapping[str, Any]) -> str:
        """从常见错误体里取一句说明：`error` / `detail` / `message`，嵌套也认。"""

        for key in ("error", "detail", "message"):
            value = payload.get(key)
            if isinstance(value, str):
                return value
            if isinstance(value, Mapping):
                inner = value.get("message")
                if isinstance(inner, str):
                    return inner
        return ""

    def _redact(self, text: str) -> str:
        """把密钥从任意文本里抹掉；太短的值不处理，避免误伤正常文字。"""

        if len(self._api_key) < MIN_REDACT_LENGTH:
            return text
        return text.replace(self._api_key, "********")
