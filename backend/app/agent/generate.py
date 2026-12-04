"""逐根生成决策：一次读库取 K 线，按时间顺序渲染、取响应、校验、落库。

## 顺序推进

第 i 根的提示词要包含前 i-1 根决策累积出的持仓（`app.agent.position`），因此同一标的
必须严格按时间顺序一根一根走。不同标的互不依赖，可以并行——并行度由装配层
（`app.jobs`）按 `agent.max_concurrency` 控制，本模块只跑一个标的。

## 三条不变量

- **前视隔离**：每根只把 `bars[0..i]` 交给 `build_variables`，它内部还会再按 `as_of`
  丢弃更晚的根；指标用切片里全部可见根计算。
- **缓存命中不调模型**：`prompt_hash` 相同就复用已落库的原文并重新校验。这是复现的前提，
  不是省钱手段——同一套 prompt 两次独立调用会出现仓位动作反转（PL 的 12 点实验：2/12）。
- **失败不中断**：`AgentChatError` 落一行 `failed` / `timeout` 并按 `hold` 推进，继续
  下一根；整批结束后由装配层统计「缺失 N 根」。

## 上限在前置校验

单批次根数上限（默认 500，可在设置页 `agent.batch_bar_limit` 调整）在 `plan_generation`
里就拒绝：按区间与周期算出**应有的**根数（日线走交易日历，不按「每 30 天一个月」粗估），
超出直接 400 并说清上限，不许跑到一半才失败。
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from datetime import time as day_start
from decimal import Decimal
from uuid import uuid4

from app.agent.client import AgentChatError, ChatMessage
from app.agent.decisions import find_cached_response, find_run_decision, save_decision
from app.agent.position import DEFAULT_EQUITY, VirtualPosition, advance_position
from app.agent.preview import get_template
from app.agent.prompt import (
    AgentTemplate,
    InstrumentMeta,
    RiskConventions,
    build_variables,
    prompt_hash,
    render_template,
)
from app.agent.response import AgentDecision, validate_response
from app.agent.service import (
    chat_completion,
    conventions_from_settings,
    instrument_meta,
    load_agent_config,
)
from app.core import Bar, Timeframe, ValidationError
from app.instrument import Instrument, get_instrument
from app.market import expected_open_times, load_candles, resolve_candle_source
from app.settings import read_settings
from app.shared import bar_seconds

__all__ = [
    "BarOutcome",
    "Chat",
    "GenerationPlan",
    "GenerationPlanItem",
    "InstrumentOutcome",
    "plan_generation",
    "run_instrument",
]

#: 一次模型调用的形状：拿一组消息换一段回复。测试用它注入假端点，生产用
#: `app.agent.chat_completion`（同一份配置、重试与错误脱敏）。
Chat = Callable[[Sequence[ChatMessage]], str]


@dataclass(frozen=True, slots=True)
class GenerationPlanItem:
    """一个标的的生成计划：已读好的 K 线切片与它自己的批次标识。"""

    inst_id: str
    run_key: str
    source: str
    meta: InstrumentMeta
    bars: tuple[Bar, ...]


@dataclass(frozen=True, slots=True)
class GenerationPlan:
    """一次生成批次：参数、模板与逐标的的 K 线切片。"""

    run_key: str
    bar: str
    start: datetime
    end: datetime
    template: AgentTemplate
    conventions: RiskConventions
    equity: Decimal
    items: tuple[GenerationPlanItem, ...]

    @property
    def total_bars(self) -> int:
        """本批次要生成的决策行数（各标的根数之和）。"""

        return sum(len(item.bars) for item in self.items)


@dataclass(frozen=True, slots=True)
class BarOutcome:
    """一根 bar 的处理结果；装配层按它累计进度。"""

    inst_id: str
    as_of: datetime
    status: str
    #: 是否真的调用了模型。
    called: bool
    #: 是否复用了缓存原文。
    cached: bool
    #: 是否跳过了本批次已生成的行（断点续跑）。
    skipped: bool


@dataclass(frozen=True, slots=True)
class InstrumentOutcome:
    """一个标的跑完后的计数；`missing` 是状态不是 `ok` 的行数。"""

    inst_id: str
    run_key: str
    total_bars: int
    generated: int
    model_calls: int
    cached: int
    skipped: int
    failed: int
    missing: int


def plan_generation(
    *,
    inst_ids: Sequence[str],
    bar: str,
    start_date: date,
    end_date: date,
    template_id: str,
    run_key: str | None = None,
    equity: Decimal = DEFAULT_EQUITY,
) -> GenerationPlan:
    """校验请求并读好每根要用的 K 线切片；不合规在这里就抛 `ValidationError`（400）。

    超上限用「应有的根数」判断：日线按交易日历逐日推（`expected_open_times`），其余周期
    按固定步长折算。两种都是请求区间的真实规模，不拿粗略的月数估算。
    """

    canonical = Timeframe.parse(bar).value
    if start_date > end_date:
        raise ValidationError(f"区间起点 {start_date} 晚于终点 {end_date}")
    if equity <= 0:
        raise ValidationError(f"名义权益必须大于 0, 实际 {equity}")
    wanted = tuple(dict.fromkeys(value.strip() for value in inst_ids if value.strip()))
    if not wanted:
        raise ValidationError("至少要选一个标的")

    instruments = [_require_instrument(inst_id) for inst_id in wanted]
    config = load_agent_config()
    if not config.model:
        # 每一行都要记 `model`：不知道用的是哪个模型，这批决策事后无法解释，不如现在就拒。
        raise ValidationError("模型名还没配置：请在设置页填写，或注入 AGENT_MODEL")
    start = datetime.combine(start_date, day_start.min, tzinfo=UTC)
    end = datetime.combine(end_date + timedelta(days=1), day_start.min, tzinfo=UTC)
    expected = sum(_expected_bars(start, end, canonical, item.asset_type) for item in instruments)
    _require_within_limit(expected, config.batch_bar_limit, start_date, end_date)

    template = get_template(template_id)
    conventions = conventions_from_settings(read_settings())
    batch_key = (run_key or "").strip() or "ag_" + uuid4().hex[:24]
    items = tuple(
        _plan_item(
            instrument,
            canonical,
            start,
            end,
            run_key=f"{batch_key}:{instrument.symbol}",
        )
        for instrument in instruments
    )
    _require_within_limit(
        sum(len(item.bars) for item in items),
        config.batch_bar_limit,
        start_date,
        end_date,
    )
    return GenerationPlan(
        run_key=batch_key,
        bar=canonical,
        start=start,
        end=end,
        template=template,
        conventions=conventions,
        equity=equity,
        items=items,
    )


def run_instrument(
    item: GenerationPlanItem,
    plan: GenerationPlan,
    *,
    chat: Chat = chat_completion,
    on_bar: Callable[[BarOutcome], None] | None = None,
) -> InstrumentOutcome:
    """按时间顺序跑完一个标的；缓存命中不调模型，失败按 `hold` 继续。

    `chat` 是模型调用的注入点：生产是 `chat_completion`，测试换成假端点就能断言调用
    次数与注入失败。`on_bar` 每根回调一次，装配层据此给出「已生成 / 总数」。
    """

    model = load_agent_config().model
    position = VirtualPosition(equity=plan.equity)
    counters = _Counters()
    bars = item.bars
    for index, bar in enumerate(bars):
        as_of = bar.open_time
        variables = build_variables(
            bars[: index + 1],
            meta=item.meta,
            position=position.context(),
            conventions=plan.conventions,
            as_of=as_of,
            bars_count=plan.template.bars_count,
        )
        rendered = render_template(plan.template, variables)
        digest = prompt_hash(rendered)
        stored = find_run_decision(
            run_key=item.run_key,
            inst_id=item.inst_id,
            as_of=as_of,
            prompt_hash=digest,
        )
        if stored is not None:
            # 断点续跑：这一根本批次已经生成过，不重跑、不改写，只按落库的动作推进仓位。
            counters.skipped += 1
            action, weight, status = stored.action, stored.weight, stored.response_status
            called = cached = False
        else:
            decision, latency_ms, called, cached = _decide(
                item,
                bar=bar,
                messages=(
                    {"role": "system", "content": rendered.system},
                    {"role": "user", "content": rendered.user},
                ),
                digest=digest,
                model=model,
                chat=chat,
            )
            save_decision(
                run_key=item.run_key,
                inst_id=item.inst_id,
                bar=plan.bar,
                as_of=as_of,
                template=plan.template,
                model=model,
                prompt_hash=digest,
                decision=decision,
                latency_ms=latency_ms,
                now=datetime.now(UTC).replace(microsecond=0),
            )
            counters.cached += int(cached)
            action, weight, status = decision.action, decision.weight, decision.response_status
        counters.generated += 1
        counters.model_calls += int(called)
        counters.record(status)
        if on_bar is not None:
            on_bar(
                BarOutcome(
                    inst_id=item.inst_id,
                    as_of=as_of,
                    status=status,
                    called=called,
                    cached=cached,
                    skipped=stored is not None,
                )
            )
        position = advance_position(position, action=action, weight=weight, close=bar.close)
    return counters.outcome(item)


def _decide(
    item: GenerationPlanItem,
    *,
    bar: Bar,
    messages: Sequence[ChatMessage],
    digest: str,
    model: str,
    chat: Chat,
) -> tuple[AgentDecision, int, bool, bool]:
    """取这一根的决策：先查缓存，没有才调模型；失败降级成 `hold`。

    返回 `(决策, 耗时毫秒, 是否调用模型, 是否命中缓存)`。缓存原文会重新校验一遍——校验器
    是纯函数，重跑一次保证缓存行与当前校验规则一致，而不是把旧结论原样搬过来。
    """

    cached_raw = find_cached_response(
        inst_id=item.inst_id,
        as_of=bar.open_time,
        prompt_hash=digest,
        model=model,
    )
    if cached_raw is not None:
        return validate_response(cached_raw, last_price=bar.close), 0, False, True
    started = time.perf_counter()
    try:
        raw = chat(messages)
    except AgentChatError as exc:
        return _chat_failure(exc), _elapsed_ms(started), True, False
    return validate_response(raw, last_price=bar.close), _elapsed_ms(started), True, False


def _chat_failure(exc: AgentChatError) -> AgentDecision:
    """把一次调用失败折成一行决策：`hold` + 失败原因，原文留空。

    原因进 `warnings` 的第一条（`chat_error: ...`）：`response_raw` 只放模型原文，写进去
    就成了假话。状态按异常自带的 `kind` 区分超时与其它失败。
    """

    status = "timeout" if exc.kind == "timeout" else "failed"
    return AgentDecision(
        action="hold",
        weight=Decimal(0),
        target_price=None,
        stop_price=None,
        confidence=None,
        reason="",
        response_status=status,
        warnings=(f"chat_error: {exc}",),
        raw="",
    )


@dataclass(slots=True)
class _Counters:
    """一个标的的累计计数；可变对象，只在单线程里累加。"""

    generated: int = 0
    model_calls: int = 0
    cached: int = 0
    skipped: int = 0
    failed: int = 0
    missing: int = 0

    def record(self, status: str) -> None:
        """按落库状态累计「调用失败」与「决策缺失」；`ok` 之外的都算缺失。"""

        if status in ("failed", "timeout"):
            self.failed += 1
        if status != "ok":
            self.missing += 1

    def outcome(self, item: GenerationPlanItem) -> InstrumentOutcome:
        return InstrumentOutcome(
            inst_id=item.inst_id,
            run_key=item.run_key,
            total_bars=len(item.bars),
            generated=self.generated,
            model_calls=self.model_calls,
            cached=self.cached,
            skipped=self.skipped,
            failed=self.failed,
            missing=self.missing,
        )


def _require_instrument(inst_id: str) -> Instrument:
    """标的必须已同步；不认识的标识明确报错，不猜、不跳过。"""

    instrument = get_instrument(inst_id)
    if instrument is None:
        raise ValidationError(f"未找到标的 {inst_id}; 请先同步标的")
    return instrument


def _plan_item(
    instrument: Instrument,
    bar: str,
    start: datetime,
    end: datetime,
    *,
    run_key: str,
) -> GenerationPlanItem:
    """读一个标的的 K 线切片；一根都没有时说明是哪个标的、哪个区间。"""

    source = resolve_candle_source(instrument, bar)
    bars = tuple(
        candle
        for candle in load_candles(instrument.symbol, bar, start=start, end=end, source=source)
        if candle.confirm
    )
    if not bars:
        raise ValidationError(
            f"{instrument.symbol} 在 {start.date()}~{(end - timedelta(days=1)).date()} "
            f"没有已收盘的 {bar} K 线"
        )
    return GenerationPlanItem(
        inst_id=instrument.symbol,
        run_key=run_key,
        source=source,
        meta=instrument_meta(instrument, bar),
        bars=bars,
    )


def _expected_bars(
    start: datetime,
    end: datetime,
    bar: str,
    asset_type: str,
) -> int:
    """请求区间内「应有」的根数：日线走交易日历，其余周期按固定步长折算。"""

    if bar == "1d":
        return len(expected_open_times(start, end, bar, asset_type))
    return math.ceil((end - start).total_seconds() / bar_seconds(bar))


def _require_within_limit(
    bars: int,
    limit: int,
    start_date: date,
    end_date: date,
) -> None:
    """超过单批次上限直接拒绝：说清上限、实际规模与怎么改。"""

    if bars <= limit:
        return
    raise ValidationError(
        f"本次请求 {bars} 根（{start_date}~{end_date}）超过单批次上限 {limit} 根；"
        "请缩短区间或减少标的，或在设置页调大 agent 批次数上限"
    )


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
