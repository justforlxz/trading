"""Agent 端点配置与连通性自测的唯一 HTTP 出口。

端点只做请求校验与响应组装：配置的读写、环境变量兜底、超时与重试都在 `app.agent` 里。
本文件不出现任何上游客户端，读路径守卫因此不适用——自测本身是一次显式触发的写操作
（发一次请求），不是 GET 里顺手探上游。

- `GET /api/agent-config` 返回地址、模型、并发、超时、重试与「密钥是否已配置」，
  永不返回密钥明文；
- `PUT /api/agent-config` 按字段部分更新，未提交的字段保持原值；地址非法返回 400；
- `POST /api/agent-config/test` 发一句固定 prompt，返回耗时、模型名与是否成功；失败时
  `error` 是可读原因，不含密钥片段。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.agent import (
    AgentConfig,
    load_agent_config,
    save_agent_config,
    test_connection,
)
from app.api.schemas import (
    AgentConfigResponse,
    AgentConfigTestResponse,
    AgentConfigUpdate,
)

__all__ = ["agent_router"]

agent_router = APIRouter(tags=["agent"])


@agent_router.get("/agent-config", response_model=AgentConfigResponse)
def get_agent_configuration() -> AgentConfigResponse:
    """当前生效的端点配置：设置文档优先，环境变量兜底，密钥只报是否已配置。"""

    return _response(load_agent_config())


@agent_router.put("/agent-config", response_model=AgentConfigResponse)
def put_agent_configuration(payload: AgentConfigUpdate) -> AgentConfigResponse:
    """按字段部分更新端点配置；未提交的字段保持库中原值。"""

    return _response(
        save_agent_config(
            base_url=payload.base_url,
            model=payload.model,
            max_concurrency=payload.max_concurrency,
            timeout_seconds=payload.timeout_seconds,
            max_retries=payload.max_retries,
            retry_backoff_seconds=payload.retry_backoff_seconds,
        )
    )


@agent_router.post("/agent-config/test", response_model=AgentConfigTestResponse)
def post_agent_config_test() -> AgentConfigTestResponse:
    """用同一套客户端发一句固定 prompt，如实返回耗时与成败。"""

    result = test_connection()
    return AgentConfigTestResponse(
        ok=result.ok,
        model=result.model,
        elapsed_ms=result.elapsed_ms,
        reply=result.reply,
        error=result.error,
    )


def _response(config: AgentConfig) -> AgentConfigResponse:
    """域对象 → 响应模型：密钥明文留在进程内，只发布「是否已配置」。"""

    return AgentConfigResponse(
        base_url=config.base_url,
        model=config.model,
        max_concurrency=config.max_concurrency,
        timeout_seconds=config.timeout_seconds,
        max_retries=config.max_retries,
        retry_backoff_seconds=config.retry_backoff_seconds,
        api_key_configured=config.api_key_configured,
    )
