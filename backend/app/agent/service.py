"""Agent 端点配置与连通性自测。

## 两个真源，各管一段

- **地址与模型**：设置文档的 `agent` 分组（可改、落库）。留空表示「用环境变量里的值」，
  这一层回退在 `_config_from` 里，与 `okx_api_key` 的「库里优先、环境变量兜底」同一写法。
- **密钥**：只从环境变量 `AGENT_API_KEY` 读，**不落库、不回显、不进日志**。本模块没有
  任何写入密钥的入口。

并发上限、超时与重试参数也在这个分组里：执行侧按它们限制并发与等待，代码里不写死。
本轮只负责保存与暴露，真正的并发调度在后续节点。

## 自测

`test_connection` 发一句固定 prompt，返回耗时、模型名与是否成功。失败不抛异常，而是
把可读原因放进结果——设置页要能显示「认证失败」，而不是一个 500。
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlparse

import httpx

from app.agent.client import ChatMessage, OpenAiCompatibleProvider
from app.agent.prompt import (
    DEFAULT_STOP_MULT,
    DEFAULT_TP_MULT,
    InstrumentMeta,
    RiskConventions,
)
from app.config import get_settings
from app.core import TradingError, ValidationError
from app.instrument import Instrument, display_symbol
from app.settings import DEFAULT_AGENT, SettingsRecord, load_settings, save_settings

__all__ = [
    "FALLBACK_WEIGHT_PERCENT",
    "TEST_PROMPT",
    "AgentConfig",
    "AgentTestResult",
    "ChatExchange",
    "chat_completion",
    "chat_exchange",
    "conventions_from_settings",
    "instrument_meta",
    "load_agent_config",
    "save_agent_config",
    "test_connection",
]

#: 自测用的固定 prompt：只要能拿到一段回复就算连通，不判断回复内容对不对。
TEST_PROMPT: ChatMessage = {
    "role": "user",
    "content": "这是一次连通性自检，请只回复 OK。",
}
#: 回复只带前一段进响应：设置页显示的是「通了没有」，不是完整对话记录。
MAX_REPLY_PREVIEW = 200
#: 设置文档里没写单笔权重上限时的兜底百分比（与提示词预览共用）。
FALLBACK_WEIGHT_PERCENT = Decimal("35")
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class AgentConfig:
    """一份生效中的端点配置。

    `api_key` 是明文，只允许进程内使用；HTTP 层只能读 `api_key_configured`。
    """

    base_url: str
    model: str
    #: 明文密钥。`repr=False` 让它不会出现在 `repr()`、日志与断言失败的输出里。
    api_key: str | None = field(repr=False)
    max_concurrency: int
    timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float
    #: 单批次最多生成多少根决策；超出在前置校验拒绝（见 `app.agent.generate`）。
    batch_bar_limit: int

    @property
    def api_key_configured(self) -> bool:
        return bool(self.api_key)


@dataclass(frozen=True, slots=True)
class ChatExchange:
    """一次对话的回复与实际使用的模型名。"""

    reply: str
    model: str


@dataclass(frozen=True, slots=True)
class AgentTestResult:
    """一次连通性自测的结果；`error` 已是可读文案，且不含密钥。"""

    ok: bool
    model: str
    elapsed_ms: int
    reply: str | None
    error: str | None


def normalize_agent_base_url(value: str) -> str:
    """校验并规范化端点地址；空串表示「用环境变量里的值」。

    只接受 `http://` / `https://` 且必须带主机名：地址写错时上游会返回一个与配置无关
    的 4xx，与其让人猜，不如在保存时就 400。
    """

    text = value.strip().rstrip("/")
    if not text:
        return ""
    try:
        parsed = urlparse(text)
    except ValueError:
        raise ValidationError("模型端点地址不是合法的 URL") from None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValidationError("模型端点地址必须是 http:// 或 https:// 开头的完整地址")
    return text


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _integer(group: Mapping[str, Any], key: str) -> int:
    value = group.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else DEFAULT_AGENT[key]


def _number(group: Mapping[str, Any], key: str) -> float:
    value = group.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return DEFAULT_AGENT[key]
    return float(value)


def _config_from(record: SettingsRecord) -> AgentConfig:
    """把设置文档的一组与进程环境变量合成一份生效配置。"""

    runtime = get_settings()
    group = record.agent
    base_url = _text(group.get("base_url")) or runtime.agent_base_url.strip()
    model = _text(group.get("model")) or runtime.agent_model.strip()
    return AgentConfig(
        base_url=base_url.rstrip("/"),
        model=model,
        api_key=runtime.agent_api_key.strip() or None,
        max_concurrency=_integer(group, "max_concurrency"),
        timeout_seconds=_number(group, "timeout_seconds"),
        max_retries=_integer(group, "max_retries"),
        retry_backoff_seconds=_number(group, "retry_backoff_seconds"),
        batch_bar_limit=_integer(group, "batch_bar_limit"),
    )


def load_agent_config() -> AgentConfig:
    """当前生效的端点配置：设置文档优先，环境变量兜底。"""

    return _config_from(load_settings())


def save_agent_config(
    *,
    base_url: str | None = None,
    model: str | None = None,
    max_concurrency: int | None = None,
    timeout_seconds: float | None = None,
    max_retries: int | None = None,
    retry_backoff_seconds: float | None = None,
    batch_bar_limit: int | None = None,
) -> AgentConfig:
    """按字段部分更新端点配置；未提交的字段保持库中原值。

    一个字段都没提交时抛 `ValidationError`（400）：空请求多半是调用方写错了，静默
    成功会让设置页显示「已保存」而实际什么也没发生。
    """

    changes: dict[str, Any] = {}
    if base_url is not None:
        changes["base_url"] = normalize_agent_base_url(base_url)
    if model is not None:
        changes["model"] = model.strip()
    if max_concurrency is not None:
        changes["max_concurrency"] = max_concurrency
    if timeout_seconds is not None:
        changes["timeout_seconds"] = timeout_seconds
    if max_retries is not None:
        changes["max_retries"] = max_retries
    if retry_backoff_seconds is not None:
        changes["retry_backoff_seconds"] = retry_backoff_seconds
    if batch_bar_limit is not None:
        changes["batch_bar_limit"] = batch_bar_limit
    if not changes:
        raise ValidationError("没有要更新的项")
    return _config_from(save_settings(agent=changes))


def _provider(
    config: AgentConfig,
    *,
    transport: httpx.BaseTransport | None = None,
) -> OpenAiCompatibleProvider:
    """按一份配置装配客户端；缺地址或缺模型时直接说缺什么。"""

    if not config.base_url:
        raise ValidationError("模型端点地址还没配置：请在设置页填写，或注入 AGENT_BASE_URL")
    if not config.model:
        raise ValidationError("模型名还没配置：请在设置页填写，或注入 AGENT_MODEL")
    return OpenAiCompatibleProvider(
        base_url=config.base_url,
        model=config.model,
        api_key=config.api_key,
        max_retries=config.max_retries,
        retry_backoff_seconds=config.retry_backoff_seconds,
        transport=transport,
    )


def _chat(
    config: AgentConfig,
    messages: Sequence[ChatMessage],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """用一份已经读到的配置发一次对话；超时取配置里的值。"""

    return _provider(config, transport=transport).chat(
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        timeout=config.timeout_seconds,
    )


def chat_completion(
    messages: Sequence[ChatMessage],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """用当前生效的配置发一次对话，返回第一段回复文本。"""

    return _chat(
        load_agent_config(),
        messages,
        temperature=temperature,
        max_tokens=max_tokens,
        transport=transport,
    )


def chat_exchange(
    messages: Sequence[ChatMessage],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> ChatExchange:
    """用当前生效的配置发一次对话，同时返回实际使用的模型名。

    分析建议要把「这次用的哪个模型」写进响应与落库，因此不能只拿回复文本：再读一次
    配置既多一次库读，也可能读到与这次调用不同的值。
    """

    config = load_agent_config()
    return ChatExchange(
        reply=_chat(
            config,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            transport=transport,
        ),
        model=config.model,
    )


def test_connection(*, transport: httpx.BaseTransport | None = None) -> AgentTestResult:
    """发一句固定 prompt，返回耗时、模型名与成败；失败给可读原因而不抛异常。"""

    config = load_agent_config()
    started = time.perf_counter()
    try:
        reply = _chat(config, [TEST_PROMPT], transport=transport)
    except TradingError as exc:
        return AgentTestResult(
            ok=False,
            model=config.model,
            elapsed_ms=_elapsed_ms(started),
            reply=None,
            error=str(exc),
        )
    return AgentTestResult(
        ok=True,
        model=config.model,
        elapsed_ms=_elapsed_ms(started),
        reply=" ".join(reply.split())[:MAX_REPLY_PREVIEW],
        error=None,
    )


def conventions_from_settings(record: SettingsRecord) -> RiskConventions:
    """提示词里的风控约定：单笔权重上限读设置里的风险阈值，止损止盈用默认倍数。

    预览与逐根生成共用这一份口径：两处各写一遍，「预览里看到的上限」与「生成时用的
    上限」迟早会不一致。
    """

    percent = _decimal(record.risk.get("max_single_instrument_weight_pct"))
    weight = (percent if percent is not None else FALLBACK_WEIGHT_PERCENT) / _HUNDRED
    return RiskConventions(
        max_weight=weight,
        default_stop_mult=DEFAULT_STOP_MULT,
        default_tp_mult=DEFAULT_TP_MULT,
    )


def instrument_meta(instrument: Instrument, bar: str) -> InstrumentMeta:
    """标的行 → 提示词用的元信息；周期用规范写法（上游别名已在适配层换掉）。"""

    return InstrumentMeta(
        inst_id=instrument.symbol,
        display_symbol=display_symbol(instrument),
        inst_type=instrument.inst_type,
        bar=bar,
        quote_ccy=instrument.quote_currency,
    )


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        return Decimal(str(value).strip())
    except InvalidOperation:
        return None


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
