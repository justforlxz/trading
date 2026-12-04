"""Agent 端点契约：地址、模型、并发、超时、重试参数与连通性自测结果。

密钥不在本契约里：请求不接受，响应不返回，只给一个 `api_key_configured` 布尔。它只经
环境变量 `AGENT_API_KEY` 注入，错误信息里也只说「认证失败」。

数值区间与设置域的读取收紧共用 `app.settings` 的常量：契约放宽一个数，读侧就会把一个
越界的旧值悄悄收紧回来，两处各写一遍迟早对不上。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from app.settings import (
    AGENT_MAX_CONCURRENCY_RANGE,
    AGENT_MAX_RETRIES_RANGE,
    AGENT_RETRY_BACKOFF_SECONDS_RANGE,
    AGENT_TIMEOUT_SECONDS_RANGE,
)

__all__ = [
    "AgentConfigResponse",
    "AgentConfigTestResponse",
    "AgentConfigUpdate",
]


class AgentConfigUpdate(BaseModel):
    """端点配置的可写字段；不提交的字段保持库中原值。

    地址留空表示「用环境变量里的值」，非空必须是 `http://` 或 `https://` 开头的完整
    地址（否则 400）。模型名同理可以留空。并发、超时与重试的区间与设置域共用一份常量。
    """

    model_config = ConfigDict(extra="forbid")

    base_url: str | None = Field(default=None, max_length=2048)
    model: str | None = Field(default=None, max_length=128)
    max_concurrency: int | None = Field(
        default=None,
        ge=AGENT_MAX_CONCURRENCY_RANGE[0],
        le=AGENT_MAX_CONCURRENCY_RANGE[1],
    )
    timeout_seconds: float | None = Field(
        default=None,
        ge=AGENT_TIMEOUT_SECONDS_RANGE[0],
        le=AGENT_TIMEOUT_SECONDS_RANGE[1],
    )
    max_retries: int | None = Field(
        default=None,
        ge=AGENT_MAX_RETRIES_RANGE[0],
        le=AGENT_MAX_RETRIES_RANGE[1],
    )
    retry_backoff_seconds: float | None = Field(
        default=None,
        ge=AGENT_RETRY_BACKOFF_SECONDS_RANGE[0],
        le=AGENT_RETRY_BACKOFF_SECONDS_RANGE[1],
    )


class AgentConfigResponse(BaseModel):
    """生效中的端点配置；地址与模型是合并了环境变量兜底之后的值。"""

    base_url: str
    model: str
    max_concurrency: int
    timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float
    #: 密钥是否已由环境变量注入；明文永不出现在响应里。
    api_key_configured: bool

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    # 空串是默认值：地址与模型可以由环境变量注入，也可以在这里保存。
                    "base_url": "",
                    "model": "",
                    "max_concurrency": 8,
                    "timeout_seconds": 60.0,
                    "max_retries": 2,
                    "retry_backoff_seconds": 0.5,
                    "api_key_configured": False,
                }
            ]
        }
    )


class AgentConfigTestResponse(BaseModel):
    """一次连通性自测的结果；失败时 `error` 是可读原因，且不含密钥。

    `reply` 与 `error` 各占一半：成功时只有 `reply`，失败时只有 `error`。两者都给默认值
    `None`，因为 FastAPI 导出契约时会丢掉 example 里的 `null` 字段——声明成必填的话，
    生成的 MSW fixture 就会缺字段，与契约自相矛盾。
    """

    ok: bool
    model: str
    elapsed_ms: int
    reply: str | None = None
    error: str | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "ok": True,
                    "model": "group/flash",
                    "elapsed_ms": 5187,
                    "reply": "OK",
                    "error": None,
                }
            ]
        }
    )
