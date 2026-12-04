"""Agent 端点契约：地址、模型、并发、超时、重试参数与连通性自测结果。

密钥不在本契约里：请求不接受，响应不返回，只给一个 `api_key_configured` 布尔。它只经
环境变量 `AGENT_API_KEY` 注入，错误信息里也只说「认证失败」。

数值区间与设置域的读取收紧共用 `app.settings` 的常量：契约放宽一个数，读侧就会把一个
越界的旧值悄悄收紧回来，两处各写一遍迟早对不上。
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.agent import BARS_COUNT_RANGE, DEFAULT_BARS_COUNT, DEFAULT_TEMPLATE
from app.api.schemas.common import Bar, DecimalString, UtcDatetime
from app.settings import (
    AGENT_BATCH_BAR_LIMIT_RANGE,
    AGENT_MAX_CONCURRENCY_RANGE,
    AGENT_MAX_RETRIES_RANGE,
    AGENT_RETRY_BACKOFF_SECONDS_RANGE,
    AGENT_TIMEOUT_SECONDS_RANGE,
)

__all__ = [
    "AdviceContextPayload",
    "AdviceNewsRefItem",
    "AdvicePayload",
    "AgentConfigResponse",
    "AgentConfigTestResponse",
    "AgentConfigUpdate",
    "AgentDecisionGenerateRequest",
    "AgentDecisionItem",
    "AgentDecisionProgress",
    "AgentPositionPreview",
    "AgentTemplateItem",
    "AgentTemplateListResponse",
    "AgentTemplatePreviewRequest",
    "AgentTemplatePreviewResponse",
    "AgentTemplateUpdate",
    "InstrumentAdviceRequest",
    "InstrumentAdviceResponse",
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
    batch_bar_limit: int | None = Field(
        default=None,
        ge=AGENT_BATCH_BAR_LIMIT_RANGE[0],
        le=AGENT_BATCH_BAR_LIMIT_RANGE[1],
    )


class AgentConfigResponse(BaseModel):
    """生效中的端点配置；地址与模型是合并了环境变量兜底之后的值。"""

    base_url: str
    model: str
    max_concurrency: int
    timeout_seconds: float
    max_retries: int
    retry_backoff_seconds: float
    #: 单批次生成决策的根数上限；超出在前置校验就拒绝。
    batch_bar_limit: int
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
                    "batch_bar_limit": 500,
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


# ---------------------------------------------------------------- 提示词模板

_TEMPLATE_EXAMPLE = {
    "id": "t1",
    "name": "默认",
    "version": 3,
    "system": "你是量化交易助手。只输出 JSON，不要解释。",
    "user": (
        "标的 {{inst_id}}，周期 {{bar}}，当前时间 {{as_of}}。\n"
        "行情（最近 {{bars_count}} 根，由早到晚）：\n"
        "{{bars_table}}\n"
        "ATR20={{atr20}}；建议止损 {{default_stop_mult}}×ATR20、"
        "止盈 {{default_tp_mult}}×ATR20。\n"
        "{{contract}}"
    ),
    "bars_count": DEFAULT_BARS_COUNT,
}

_PREVIEW_EXAMPLE = {
    "template_id": "t1",
    "template_version": 3,
    "inst_id": "BTC-USDT",
    "bar": "1d",
    "as_of": "2026-11-30T16:00:00Z",
    "system": "你是量化交易助手。只输出 JSON，不要解释。",
    "user": (
        "标的 BTC-USDT（BTC-USDT，SPOT），周期 1d，当前时间 2026-11-30T16:00:00Z（UTC）。\n"
        "当前持仓：flat 0，成本 --，浮盈亏 --，权益 10000。\n"
        "行情（最近 20 根，由早到晚，每行：时间 开 高 低 收 量）：\n"
        "2026-11-30 16:00 67900 68420.5 67780 68153.2 1234.5678\n"
        "ATR20=1204.35（占价 1.77%），MA20=67310.4，MA60=65120.8，RSI14=58.42。\n"
        "风控约定：单笔权重上限 0.35；建议止损 1.0×ATR20、止盈 2.0×ATR20（1:2 盈亏比）。\n"
        "输出契约：只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。"
    ),
    "variables": {
        "inst_id": "BTC-USDT",
        "display_symbol": "BTC-USDT",
        "inst_type": "SPOT",
        "bar": "1d",
        "quote_ccy": "USDT",
        "as_of": "2026-11-30T16:00:00Z",
        "last_open": "67900",
        "last_high": "68420.5",
        "last_low": "67780",
        "last_close": "68153.2",
        "last_volume": "1234.5678",
        "change_pct": "1.25",
        "bars_table": "2026-11-30 16:00 67900 68420.5 67780 68153.2 1234.5678",
        "bars_count": "20",
        "atr20": "1204.35",
        "atr_pct": "1.77",
        "ma20": "67310.4",
        "ma60": "65120.8",
        "rsi14": "58.42",
        "macd": "312.5",
        "boll_upper": "69500",
        "boll_lower": "65120",
        "position_side": "flat",
        "position_qty": "0",
        "avg_cost": "--",
        "unrealized_pnl": "--",
        "equity": "10000",
        "max_weight": "0.35",
        "default_stop_mult": "1.0",
        "default_tp_mult": "2.0",
        "contract": "输出契约：只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。",
    },
    "variables_used": [
        "as_of",
        "atr_pct",
        "atr20",
        "avg_cost",
        "bar",
        "bars_count",
        "bars_table",
        "change_pct",
        "contract",
        "default_stop_mult",
        "default_tp_mult",
        "display_symbol",
        "equity",
        "inst_id",
        "inst_type",
        "last_close",
        "last_high",
        "last_low",
        "last_open",
        "last_volume",
        "ma20",
        "ma60",
        "macd",
        "max_weight",
        "position_qty",
        "position_side",
        "quote_ccy",
        "rsi14",
        "unrealized_pnl",
    ],
    "prompt_hash": ("348b85aa1b0db6890f7c2f0e5f0d1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f"),
    "fetch_ms": 9,
    "render_ms": 3,
    "model_calls": 0,
    "db_writes": 0,
}


class AgentTemplateItem(BaseModel):
    """一份提示词模板：两段正文、行情根数与版本号。

    `version` 只在正文真正变化时递增；决策记录用它回答「当时用的是哪一版提示词」。
    """

    id: str
    name: str
    version: int
    system: str
    user: str
    bars_count: int

    model_config = ConfigDict(json_schema_extra={"examples": [_TEMPLATE_EXAMPLE]})


class AgentTemplateListResponse(BaseModel):
    """设置页模板列表；一条都没配时返回内置默认模板，列表不为空。"""

    templates: list[AgentTemplateItem]

    model_config = ConfigDict(json_schema_extra={"examples": [{"templates": [_TEMPLATE_EXAMPLE]}]})


class AgentTemplateUpdate(BaseModel):
    """保存一份模板；不提交的字段不由本接口改写。

    `bars_count` 的区间与领域层共用一份常量（10~500，默认 60）：接口放行一个越界值，
    读侧又会把它默默收紧回来，两处各写一遍迟早会不一致。
    """

    model_config = ConfigDict(extra="forbid")

    id: str = Field(..., min_length=1, max_length=64)
    name: str = Field(default="", max_length=128)
    system: str = Field(default="", max_length=8000)
    user: str = Field(..., min_length=1, max_length=16000)
    bars_count: int = Field(
        default=DEFAULT_BARS_COUNT,
        ge=BARS_COUNT_RANGE[0],
        le=BARS_COUNT_RANGE[1],
    )


class AgentPositionPreview(BaseModel):
    """预览用的持仓语境；不传就是空仓（`flat`、数量 0）。"""

    model_config = ConfigDict(extra="forbid")

    side: Literal["flat", "long", "short"] = "flat"
    qty: Decimal = Decimal(0)
    avg_cost: Decimal | None = None
    unrealized_pnl: Decimal | None = None
    equity: Decimal | None = None


class AgentTemplatePreviewRequest(BaseModel):
    """渲染一次模板：给定模板、标的、周期与时间点，不调用模型、不落库。"""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "template_id": "t1",
                    "inst_id": "BTC-USDT",
                    "bar": "1d",
                    "as_of": "2026-11-30T16:00:00Z",
                    "position": {"side": "flat", "qty": "0"},
                }
            ]
        },
    )

    template_id: str = Field(..., min_length=1, max_length=64)
    inst_id: str = Field(..., min_length=1, max_length=64)
    bar: Bar = "1d"
    #: 预览的时间点：只用 `open_time <= as_of` 的 K 线，未来数据进不了提示词。
    as_of: UtcDatetime
    position: AgentPositionPreview | None = None


class AgentTemplatePreviewResponse(BaseModel):
    """一次预览的结果：最终文本、每个变量的解析值、hash 与两段耗时。

    `model_calls` 与 `db_writes` 恒为 0，是「不调模型、不落库」的自证：预览只读已落库
    的 K 线与设置文档，渲染本身是纯函数。
    """

    template_id: str
    template_version: int
    inst_id: str
    bar: str
    as_of: UtcDatetime
    system: str
    user: str
    #: 变量名 → 渲染用的字符串值；数值已按定点格式序列化。
    variables: dict[str, str]
    #: 渲染后文本真正用到的变量（含自动追加的 `contract`）。
    variables_used: list[str]
    #: 对渲染后文本取 sha256；改模板或改数据都会换值。
    prompt_hash: str
    #: 取数耗时（读设置、读标的、读 K 线），不含渲染。
    fetch_ms: int
    #: 渲染耗时（构造变量 + 替换占位 + 取 hash）。
    render_ms: int
    #: 本次预览的模型调用次数，恒为 0。
    model_calls: int
    #: 本次预览的数据库写入次数，恒为 0。
    db_writes: int

    model_config = ConfigDict(json_schema_extra={"examples": [_PREVIEW_EXAMPLE]})


# -------------------------------------------------------------- 逐根生成决策

_GENERATE_EXAMPLE = {
    "inst_ids": ["BTC-USDT-SWAP"],
    "bar": "1d",
    "start_date": "2026-09-01",
    "end_date": "2026-10-30",
    "template_id": "t1",
    "run_key": "exp-2026-10",
    "equity": "10000",
}

_PROGRESS_EXAMPLE = {
    "batch_id": "agj_1a2b3c4d5e6f7a8b9c0d1e2f",
    "run_key": "exp-2026-10",
    "status": "succeeded",
    "bar": "1d",
    "start_date": "2026-09-01",
    "end_date": "2026-10-30",
    "template_id": "t1",
    "template_version": 1,
    "model": "group/flash",
    "total_bars": 60,
    "generated_bars": 60,
    "failed_bars": 0,
    "missing_bars": 0,
    "model_calls": 60,
    "cached_bars": 0,
    "items": [
        {
            "inst_id": "BTC-USDT-SWAP",
            "run_key": "exp-2026-10:BTC-USDT-SWAP",
            "total_bars": 60,
            "status": "succeeded",
            "generated_bars": 60,
            "failed_bars": 0,
            "missing_bars": 0,
            "model_calls": 60,
            "cached_bars": 0,
        }
    ],
    "error": None,
    "created_at": "2026-12-04T08:00:00Z",
    "finished_at": "2026-12-04T08:05:12Z",
}


class AgentDecisionGenerateRequest(BaseModel):
    """提交一批逐根决策生成；同一 ``run_key`` 重提即从断点续跑。

    ``run_key`` 省略时每次生成一个新批次标识：重新跑同一份行情会命中 ``prompt_hash``
    缓存（模型调用 0 次、结论一致），但落库行属于新批次。要给中断的任务续跑就显式传
    同一个 ``run_key``——已生成的行按唯一键跳过。
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"examples": [_GENERATE_EXAMPLE]},
    )

    inst_ids: list[str] = Field(..., min_length=1, max_length=20)
    bar: Bar = "1d"
    #: 业务日期区间，两端都含当天（与回测发起口径一致）。
    start_date: date
    end_date: date
    template_id: str = Field(default="t1", min_length=1, max_length=64)
    run_key: str | None = Field(default=None, min_length=1, max_length=96)
    #: 折算持仓数量用的名义权益；只进提示词，不参与任何结算。
    equity: DecimalString = "10000"


class AgentDecisionItem(BaseModel):
    """一个标的在当前批次里的进度。"""

    inst_id: str
    run_key: str
    total_bars: int
    status: Literal["queued", "running", "succeeded", "failed"]
    #: 已处理的根数（新生成、命中缓存与断点跳过都算已处理）。
    generated_bars: int
    #: 模型调用失败（``failed`` / ``timeout``）的根数。
    failed_bars: int
    #: 决策缺失的根数：状态不是 ``ok`` 的都算（含解析失败与非法动作）。
    missing_bars: int
    model_calls: int
    cached_bars: int


class AgentDecisionProgress(BaseModel):
    """一次生成批次的进度与结果统计；``missing_bars`` 不许被省略成 0 去装完整。"""

    batch_id: str
    #: 批次标识；逐标的是 ``run_key`` 列里的 ``{run_key}:{inst_id}``。
    run_key: str
    status: Literal["queued", "running", "succeeded", "failed"]
    bar: Bar
    start_date: date
    end_date: date
    template_id: str
    template_version: int
    model: str
    total_bars: int
    generated_bars: int
    failed_bars: int
    missing_bars: int
    model_calls: int
    cached_bars: int
    items: list[AgentDecisionItem]
    error: str | None = None
    created_at: UtcDatetime
    finished_at: UtcDatetime | None = None

    model_config = ConfigDict(json_schema_extra={"examples": [_PROGRESS_EXAMPLE]})


# ---------------------------------------------------------------- AI 分析建议

#: 建议里的动作白名单；与 `app.agent.response.ADVICE_ACTIONS` 同值。
AdviceAction = Literal["open_long", "open_short", "add", "reduce", "close", "hold"]
#: `entry_status` 由服务端算：`unknown` 只在模型没给入场区间时出现。
AdviceEntryStatus = Literal["above", "in_range", "below", "unknown"]
#: 情绪三态；没有新闻时为空。
AdviceSentiment = Literal["bullish", "neutral", "bearish"]

_ADVICE_EXAMPLE = {
    "action": "open_long",
    "confidence": "0.62",
    "entry_low": "29.4",
    "entry_high": "30.3",
    "stop_price": "27",
    "target_price": "34.5",
    "sentiment": "bullish",
    "sentiment_score": "0.35",
    "reasons": [
        "价格站上MA20并自低点反弹，短线趋势转强",
        "RSI中性，未明显超买，仍有上行空间",
        "新闻情绪偏多但波动风险高，轻仓并严格止损",
    ],
    "news_refs": [1, 2],
}

_ADVICE_RESPONSE_EXAMPLE = {
    "inst_id": "ASTS-USDT-SWAP",
    "as_of": "2026-11-30T16:00:00Z",
    "advice": _ADVICE_EXAMPLE,
    "entry_status": "below",
    "risk_reward": "1.63",
    "news_refs": [
        {
            "index": 1,
            "title": "ASTS 与运营商达成新协议",
            "url": "example.com/news/asts-deal",
            "published": "2026-12-01",
        }
    ],
    "context": {
        "last": "30.15",
        "atr20": "2.608",
        "ma20": "27.31",
        "rsi14": "51.63",
        "position_side": "long",
        "position_qty": "0.63",
    },
    "model": "group/flash",
    "elapsed_ms": 8220,
    "cached": False,
    "generated_at": "2026-12-01T12:31:00Z",
}


class InstrumentAdviceRequest(BaseModel):
    """发起一次分析：周期、模板与是否强制重算。

    `force=false` 时同一 `(inst_id, bar, prompt_hash)` 命中缓存直接返回，不调模型；
    `force=true` 才重新分析并覆盖落库结果。`template_id` 当前只有内置的一版（`t1`），
    未知标识返回 404，不静默退回默认。
    """

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {"bar": "1d", "template_id": DEFAULT_TEMPLATE.id, "force": False},
            ]
        },
    )

    bar: Bar = "1d"
    template_id: str = Field(default=DEFAULT_TEMPLATE.id, min_length=1, max_length=64)
    force: bool = False


class AdvicePayload(BaseModel):
    """模型给出的结构化建议；价位与置信度以十进制字符串承载。

    `news_refs` 是提示词里新闻列表的编号，明细在响应的顶层 `news_refs` 里。
    """

    action: AdviceAction
    confidence: DecimalString | None = None
    entry_low: DecimalString | None = None
    entry_high: DecimalString | None = None
    stop_price: DecimalString | None = None
    target_price: DecimalString | None = None
    sentiment: AdviceSentiment | None = None
    sentiment_score: DecimalString | None = None
    reasons: list[str]
    news_refs: list[int]


class AdviceNewsRefItem(BaseModel):
    """建议引用的一条新闻；`index` 与提示词里的编号一一对应。"""

    index: int
    title: str
    url: str
    #: 发布日期（`YYYY-MM-DD`）；上游没给发布时间时为空。
    published: str | None = None


class AdviceContextPayload(BaseModel):
    """这次分析的输入快照；缺值统一是短横 `--`，因此全部用字符串承载。"""

    last: str
    atr20: str
    ma20: str
    rsi14: str
    position_side: Literal["flat", "long", "short"]
    position_qty: str


class InstrumentAdviceResponse(BaseModel):
    """一次分析的结果；`cached=true` 表示这次没有调模型。

    失败（超时、限流、回复无法解析）不返回本模型，而是可读的 HTTP 错误——页面据此
    显示「分析失败，可重试」，不渲染半截数据。
    """

    inst_id: str
    as_of: UtcDatetime
    advice: AdvicePayload
    entry_status: AdviceEntryStatus
    #: 盈亏比（报酬 / 风险），由服务端按入场区间中点与方向算好；缺价位时为 `null`。
    risk_reward: DecimalString | None = None
    news_refs: list[AdviceNewsRefItem]
    context: AdviceContextPayload
    model: str
    elapsed_ms: int
    cached: bool
    generated_at: UtcDatetime

    model_config = ConfigDict(json_schema_extra={"examples": [_ADVICE_RESPONSE_EXAMPLE]})
