"""Agent 端点配置与连通性自测的唯一 HTTP 出口。

端点只做请求校验与响应组装：配置的读写、环境变量兜底、超时与重试都在 `app.agent` 里。
本文件不出现任何上游客户端，读路径守卫因此不适用——自测本身是一次显式触发的写操作
（发一次请求），不是 GET 里顺手探上游。

- `GET /api/agent-config` 返回地址、模型、并发、超时、重试与「密钥是否已配置」，
  永不返回密钥明文；
- `PUT /api/agent-config` 按字段部分更新，未提交的字段保持原值；地址非法返回 400；
- `POST /api/agent-config/test` 发一句固定 prompt，返回耗时、模型名与是否成功；失败时
  `error` 是可读原因，不含密钥片段。
- `GET /api/agent-templates` 列出设置文档里的提示词模板；一条都没配时给内置默认模板。
- `PUT /api/agent-templates` 保存一份模板；写了未定义的 `{{变量}}` 返回 400 并指出变量名。
- `POST /api/agent-templates/preview` 渲染一次提示词，返回最终文本、变量值、hash 与两段
  耗时；**不调用模型、不写数据库**（响应里的 `model_calls` / `db_writes` 恒为 0）。
"""

from __future__ import annotations

from fastapi import APIRouter

from app.agent import (
    AgentConfig,
    AgentTemplate,
    PositionContext,
    PromptPreview,
    list_templates,
    load_agent_config,
    render_preview,
    save_agent_config,
    save_template,
    test_connection,
)
from app.api.schemas import (
    AgentConfigResponse,
    AgentConfigTestResponse,
    AgentConfigUpdate,
    AgentPositionPreview,
    AgentTemplateItem,
    AgentTemplateListResponse,
    AgentTemplatePreviewRequest,
    AgentTemplatePreviewResponse,
    AgentTemplateUpdate,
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


@agent_router.get("/agent-templates", response_model=AgentTemplateListResponse)
def get_agent_templates() -> AgentTemplateListResponse:
    """设置页的模板列表；与保存共用同一份读取口径，一条都没配时返回默认模板。"""

    return AgentTemplateListResponse(templates=[_template_item(row) for row in list_templates()])


@agent_router.put("/agent-templates", response_model=AgentTemplateItem)
def put_agent_template(payload: AgentTemplateUpdate) -> AgentTemplateItem:
    """保存一份模板；内容变化时版本号 +1，未定义的变量在保存时就 400。"""

    return _template_item(
        save_template(
            template_id=payload.id,
            name=payload.name,
            system=payload.system,
            user=payload.user,
            bars_count=payload.bars_count,
        )
    )


@agent_router.post("/agent-templates/preview", response_model=AgentTemplatePreviewResponse)
def post_agent_template_preview(
    payload: AgentTemplatePreviewRequest,
) -> AgentTemplatePreviewResponse:
    """渲染一次提示词并自证「没调模型、没写库」。"""

    preview = render_preview(
        template_id=payload.template_id,
        inst_id=payload.inst_id,
        bar=payload.bar,
        as_of=payload.as_of,
        position=_position(payload.position),
    )
    return _preview_response(preview)


def _template_item(template: AgentTemplate) -> AgentTemplateItem:
    """域模板 → 响应模型；字段一一对应，不做任何裁剪。"""

    return AgentTemplateItem(
        id=template.id,
        name=template.name,
        version=template.version,
        system=template.system,
        user=template.user,
        bars_count=template.bars_count,
    )


def _position(payload: AgentPositionPreview | None) -> PositionContext | None:
    """请求里的可选持仓 → 域值对象；不传就是空仓，由域层补默认值。"""

    if payload is None:
        return None
    return PositionContext(
        side=payload.side,
        qty=payload.qty,
        avg_cost=payload.avg_cost,
        unrealized_pnl=payload.unrealized_pnl,
        equity=payload.equity,
    )


def _preview_response(preview: PromptPreview) -> AgentTemplatePreviewResponse:
    """预览结果 → 响应模型。

    `model_calls` / `db_writes` 固定为 0：这条路径没有模型客户端、也没有写入语句
    （模板走设置域的只读读取）。两个字段是契约里的占位自证，本身发现不了未来的回归；
    真正的守卫是 `tests/api/test_agent_templates.py` 里对 `chat` 打桩与 `settings`
    表行数的断言，不要在别处把它当成运行时计量。
    """

    return AgentTemplatePreviewResponse(
        template_id=preview.template.id,
        template_version=preview.template.version,
        inst_id=preview.inst_id,
        bar=preview.bar,
        as_of=preview.as_of,
        system=preview.rendered.system,
        user=preview.rendered.user,
        variables=dict(preview.variables),
        variables_used=list(preview.rendered.variables_used),
        prompt_hash=preview.prompt_hash,
        fetch_ms=preview.fetch_ms,
        render_ms=preview.render_ms,
        model_calls=0,
        db_writes=0,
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
