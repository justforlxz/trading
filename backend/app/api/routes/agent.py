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
- `POST /api/agent-decisions` 受理一批逐根决策生成，返回 `202` 与任务视图；超上限（默认
  500 根/批）在受理前就 400。
- `GET /api/agent-decisions/{batch_id}` 查一个批次的进度：已生成 / 总数 / 失败数 / 缺失数。
- `POST /api/instruments/{inst_id}/advice` 生成（或从缓存取回）一条结构化分析建议；
  `force=false` 命中缓存时不调模型。失败（超时、限流、回复无法解析）返回可读的 HTTP
  错误，不返回半截数据——页面据此显示「分析失败，可重试」。
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, HTTPException, Request

from app.agent import (
    AgentConfig,
    AgentTemplate,
    InstrumentAdvice,
    PositionContext,
    PromptPreview,
    generate_advice,
    list_templates,
    load_agent_config,
    plan_generation,
    render_preview,
    save_agent_config,
    save_template,
    test_connection,
)
from app.api.mapping import optional_decimal_str
from app.api.schemas import (
    AdviceContextPayload,
    AdviceNewsRefItem,
    AdvicePayload,
    AgentConfigResponse,
    AgentConfigTestResponse,
    AgentConfigUpdate,
    AgentDecisionGenerateRequest,
    AgentDecisionItem,
    AgentDecisionProgress,
    AgentPositionPreview,
    AgentTemplateItem,
    AgentTemplateListResponse,
    AgentTemplatePreviewRequest,
    AgentTemplatePreviewResponse,
    AgentTemplateUpdate,
    InstrumentAdviceRequest,
    InstrumentAdviceResponse,
)
from app.core import DataUnavailable
from app.jobs import AgentDecisionQueue, GenerationJobView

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
            batch_bar_limit=payload.batch_bar_limit,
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


@agent_router.post("/agent-decisions", response_model=AgentDecisionProgress, status_code=202)
def post_agent_decisions(
    payload: AgentDecisionGenerateRequest, request: Request
) -> AgentDecisionProgress:
    """受理一批逐根决策生成，返回 202 与任务视图。

    ## 一律进后台

    实测单次调用 5.19 秒：500 根排在请求线程里就是 40 分钟，HTTP 必然先超时。因此这里
    只做前置校验、读一次 K 线切片并建任务，执行在队列线程里，进度用
    `GET /api/agent-decisions/{batch_id}` 查。

    ## 超上限提前拒绝

    单批次根数上限默认 500（可在设置页调大）。按区间与周期算出的应有根数超限时返回 400
    并说清上限；不许先把任务建起来、跑到一半才失败。
    """

    plan = plan_generation(
        inst_ids=payload.inst_ids,
        bar=payload.bar,
        start_date=payload.start_date,
        end_date=payload.end_date,
        template_id=payload.template_id,
        run_key=payload.run_key,
        equity=Decimal(payload.equity),
    )
    return _progress(_decision_queue(request).submit(plan))


@agent_router.get("/agent-decisions/{batch_id}", response_model=AgentDecisionProgress)
def get_agent_decisions(batch_id: str, request: Request) -> AgentDecisionProgress:
    """查一个批次的进度；任务历史只在内存里，进程重启后查不到（重新提交即续跑）。"""

    view = _decision_queue(request).get(batch_id)
    if view is None:
        raise HTTPException(status_code=404, detail=f"未找到决策生成任务 {batch_id}")
    return _progress(view)


def _decision_queue(request: Request) -> AgentDecisionQueue:
    """装配层交给本进程的生成队列；没有装配就是部署错误，不能静默不生成。"""

    queue = getattr(request.app.state, "agent_decision_queue", None)
    if not isinstance(queue, AgentDecisionQueue):
        raise DataUnavailable("决策生成队列未启动, 请稍后重试")
    return queue


def _progress(view: GenerationJobView) -> AgentDecisionProgress:
    """任务视图 → 契约模型；结束时刻是半开区间的终点，对外显示成含当天。"""

    return AgentDecisionProgress(
        batch_id=view.batch_id,
        run_key=view.run_key,
        status=view.status,
        bar=view.bar,
        start_date=view.start.date(),
        end_date=(view.end - timedelta(days=1)).date(),
        template_id=view.template_id,
        template_version=view.template_version,
        model=view.model,
        total_bars=view.total_bars,
        generated_bars=view.generated_bars,
        failed_bars=view.failed_bars,
        missing_bars=view.missing_bars,
        model_calls=view.model_calls,
        cached_bars=view.cached_bars,
        items=[
            AgentDecisionItem(
                inst_id=item.inst_id,
                run_key=item.run_key,
                total_bars=item.total_bars,
                status=item.status,
                generated_bars=item.generated_bars,
                failed_bars=item.failed_bars,
                missing_bars=item.missing_bars,
                model_calls=item.model_calls,
                cached_bars=item.cached_bars,
            )
            for item in view.items
        ],
        error=view.error,
        created_at=view.created_at,
        finished_at=view.finished_at,
    )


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
        batch_bar_limit=config.batch_bar_limit,
        api_key_configured=config.api_key_configured,
    )


@agent_router.post(
    "/instruments/{inst_id}/advice",
    response_model=InstrumentAdviceResponse,
)
def post_instrument_advice(
    inst_id: str,
    payload: InstrumentAdviceRequest,
) -> InstrumentAdviceResponse:
    """生成或取回一条分析建议；`force=false` 命中缓存时不调模型。"""

    return _advice_response(
        generate_advice(
            inst_id=inst_id,
            bar=payload.bar,
            template_id=payload.template_id,
            force=payload.force,
        )
    )


def _advice_response(advice: InstrumentAdvice) -> InstrumentAdviceResponse:
    """域结果 → 响应模型；价位以十进制字符串承载，缺失保持 `null`。"""

    decision = advice.decision
    return InstrumentAdviceResponse(
        inst_id=advice.inst_id,
        as_of=advice.as_of,
        advice=AdvicePayload(
            action=decision.action,
            confidence=optional_decimal_str(decision.confidence),
            entry_low=optional_decimal_str(decision.entry_low),
            entry_high=optional_decimal_str(decision.entry_high),
            stop_price=optional_decimal_str(decision.stop_price),
            target_price=optional_decimal_str(decision.target_price),
            sentiment=decision.sentiment,
            sentiment_score=optional_decimal_str(decision.sentiment_score),
            reasons=list(decision.reasons),
            news_refs=list(decision.news_refs),
        ),
        entry_status=advice.entry_status,
        risk_reward=optional_decimal_str(advice.risk_reward),
        news_refs=[
            AdviceNewsRefItem(
                index=ref.index,
                title=ref.title,
                url=ref.url,
                published=ref.published,
            )
            for ref in advice.news_refs
        ],
        context=AdviceContextPayload(
            last=advice.context.last,
            atr20=advice.context.atr20,
            ma20=advice.context.ma20,
            rsi14=advice.context.rsi14,
            position_side=advice.context.position_side,
            position_qty=advice.context.position_qty,
        ),
        model=advice.model,
        elapsed_ms=advice.elapsed_ms,
        cached=advice.cached,
        generated_at=advice.generated_at,
    )
