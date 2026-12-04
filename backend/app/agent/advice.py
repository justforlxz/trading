"""AI 分析：行情 + 指标 + 持仓 + 新闻 → 结构化建议。

## 一次分析的完整链路

```
读模板与已落库 K 线 → 读该标的最近新闻 → 读当前持仓
  → 渲染提示词（`app.agent.prompt` 的纯函数）→ 算 prompt_hash
     ├─ 命中缓存且 force=false → 直接用落库的原文重新校验，cached=true（不调模型）
     └─ 否则 → 调模型（`app.agent.service`）→ 校验（`app.agent.response`）→ 落库
  → 服务端判定 entry_status → 组装响应
```

**复用而不是重写**：提示词渲染、`prompt_hash`、响应校验与模型客户端全部来自
MKACG-1040 / 1041 的实现。本模块只做编排与 IO，不另写一份解析。

## 为什么用内置模板而不是设置页里的模板

分析建议的输出契约（六个动作 + 入场区间 + 情绪 + 新闻编号）由接口固定，与回测决策的
契约（`buy` / `sell` / `hold` + 权重）不是同一份。若让用户在设置页编辑的回测模板来驱动
分析，模型会按回测契约回复，校验器只能整份降级——「能配置」反而变成「一定失败」。
因此分析用内置的一版模板（`ADVICE_TEMPLATE`，标识 `t1`），`template_id` 显式声明用的是
哪一版，未知标识直接 404，不静默退回默认。

## 两条服务端判定

- **`entry_status`**：拿模型给的 `entry_low` / `entry_high` 与现价比。模型的自我描述
  不可靠，这一项**只由服务端算**。
- **`action` 的持仓语境**：有持仓时只允许 `add` / `reduce` / `close` / `hold`；出现
  `open_long` / `open_short` 视为校验失败并降级为 `hold`，同时记 warning。

## 失败

超时、限流、回复无法解析都抛 `app.core` 的异常（HTTP 边界给可读文案），**不写半截
数据**：落库只发生在校验通过之后。页面据此显示「分析失败，可重试」。
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert

from app.agent.model import InstrumentAdviceRow
from app.agent.preview import load_window
from app.agent.prompt import (
    DEFAULT_BARS_COUNT,
    MISSING_TEXT,
    AgentTemplate,
    PositionContext,
    build_variables,
    prompt_hash,
    render_template,
)
from app.agent.response import AdviceDecision, validate_advice
from app.agent.service import chat_exchange, conventions_from_settings, instrument_meta
from app.core import Bar, DataUnavailable, NotFound, Timeframe
from app.db import session_scope
from app.instrument import Instrument, get_instrument
from app.news import NewsItem, recent_for_instrument
from app.positions import (
    account_summary,
    exchange_positions,
    list_open_manual_positions,
)
from app.settings import read_settings
from app.shared import bar_seconds

logger = logging.getLogger(__name__)

__all__ = [
    "ADVICE_CONTRACT_TEXT",
    "ADVICE_TEMPLATE",
    "ENTRY_ABOVE",
    "ENTRY_BELOW",
    "ENTRY_IN_RANGE",
    "ENTRY_UNKNOWN",
    "NEWS_LIMIT",
    "AdviceContext",
    "AdviceNewsRef",
    "InstrumentAdvice",
    "advice_template",
    "entry_status",
    "generate_advice",
    "risk_reward",
]

#: 提示词里给出的新闻条数上限：编号要能一眼对上，条数多了模型会挑花眼。
NEWS_LIMIT = 5
#: `entry_status` 的四个取值。三个正常档与接口契约一致；`unknown` 只在模型没给入场
#: 区间时出现——那时无法判定，编一个「区间内」就是假数据。
ENTRY_IN_RANGE = "in_range"
ENTRY_ABOVE = "above"
ENTRY_BELOW = "below"
ENTRY_UNKNOWN = "unknown"

_ZERO = Decimal(0)
#: 分析输出契约。它是 `{{contract}}` 变量的取值，替换掉回测决策那份契约。
ADVICE_CONTRACT_TEXT = (
    "输出契约：只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。\n"
    '字段：{"action":"open_long|open_short|add|reduce|close|hold","confidence":0.0,'
    '"entry_low":0.0,"entry_high":0.0,"stop_price":0.0,"target_price":0.0,'
    '"sentiment":"bullish|neutral|bearish","sentiment_score":0.0,'
    '"reasons":["不超过 200 字"],"news_refs":[1,2]}。\n'
    "action 必须带持仓语境：当前有持仓时只能用 add / reduce / close / hold，"
    "没有持仓时才用 open_long / open_short。\n"
    "entry_low / entry_high 是建议的入场价格区间（下沿不大于上沿）；"
    "stop_price / target_price 必须是绝对价格。\n"
    "sentiment 与 sentiment_score 只在上面给了新闻时填写，没有新闻时必须是 null。\n"
    "news_refs 是上面新闻列表里的编号，没有引用时给空数组。"
)

#: 内置的分析模板。`{{news_table}}` 只放标题与日期，正文留给用户点开看。
ADVICE_TEMPLATE = AgentTemplate(
    id="t1",
    name="默认分析",
    version=1,
    system="你是量化交易分析助手。只输出 JSON，不要解释。",
    user=(
        "标的 {{inst_id}}（{{display_symbol}}，{{inst_type}}），周期 {{bar}}，"
        "当前时间 {{as_of}}（UTC）。\n"
        "当前持仓：{{position_side}} {{position_qty}}，成本 {{avg_cost}}，"
        "浮盈亏 {{unrealized_pnl}}，权益 {{equity}}。\n"
        "行情（最近 {{bars_count}} 根，由早到晚，每行：时间 开 高 低 收 量）：\n"
        "{{bars_table}}\n"
        "ATR20={{atr20}}（占价 {{atr_pct}}%），MA20={{ma20}}，MA60={{ma60}}，"
        "RSI14={{rsi14}}，MACD={{macd}}，布林上轨={{boll_upper}}，"
        "布林下轨={{boll_lower}}。\n"
        "风控约定：单笔权重上限 {{max_weight}}；建议止损 {{default_stop_mult}}×ATR20、"
        "止盈 {{default_tp_mult}}×ATR20（1:2 盈亏比）。\n"
        "最近新闻（编号 日期 标题；只给标题与日期，正文不提供）：\n"
        "{{news_table}}\n"
        "{{contract}}"
    ),
    bars_count=DEFAULT_BARS_COUNT,
)


@dataclass(frozen=True, slots=True)
class AdviceNewsRef:
    """建议引用的一条新闻；`index` 与提示词里的编号一一对应。"""

    index: int
    title: str
    url: str
    published: str | None


@dataclass(frozen=True, slots=True)
class AdviceContext:
    """这次分析的输入快照：现价、指标与持仓，全部是定点字符串。

    与提示词里的变量同值：页面显示「当时依据什么给出这条建议」，读的人不必再回推。
    """

    last: str
    atr20: str
    ma20: str
    rsi14: str
    position_side: str
    position_qty: str


@dataclass(frozen=True, slots=True)
class InstrumentAdvice:
    """一次分析的结果；`cached` 表示这次没有调模型。"""

    inst_id: str
    bar: str
    as_of: datetime
    decision: AdviceDecision
    entry_status: str
    #: 盈亏比（报酬 / 风险），服务端按入场区间中点与方向算好；缺失为 `None`。
    risk_reward: Decimal | None
    news_refs: tuple[AdviceNewsRef, ...]
    context: AdviceContext
    model: str
    elapsed_ms: int
    cached: bool
    generated_at: datetime


def advice_template(template_id: str) -> AgentTemplate:
    """按标识取分析模板；当前只有内置的一版，未知标识按 `NotFound`（404）报错。"""

    wanted = template_id.strip()
    if wanted != ADVICE_TEMPLATE.id:
        raise NotFound(f"未找到分析模板 {wanted}")
    return ADVICE_TEMPLATE


def entry_status(
    last: Decimal | None,
    entry_low: Decimal | None,
    entry_high: Decimal | None,
) -> str:
    """现价落在入场区间的哪一侧；缺任一价格时无法判定。

    **只由服务端算**：模型对「现价在不在区间内」的自我描述不可靠，采信它等于把
    「追高」写成「区间内，可执行」。
    """

    if last is None or entry_low is None or entry_high is None:
        return ENTRY_UNKNOWN
    if last > entry_high:
        return ENTRY_ABOVE
    if last < entry_low:
        return ENTRY_BELOW
    return ENTRY_IN_RANGE


#: 盈亏比保留两位小数：接口给数值，展示层再决定显示几位。
_RISK_REWARD_QUANT = Decimal("0.01")
#: 有持仓时这几个动作沿用持仓方向；`open_short` 单独判空头。
_POSITION_ACTIONS = frozenset({"add", "reduce", "close"})


def risk_reward(
    action: str,
    entry_low: Decimal | None,
    entry_high: Decimal | None,
    stop_price: Decimal | None,
    target_price: Decimal | None,
    position_side: str = "flat",
) -> Decimal | None:
    """盈亏比：入场取区间中点，按方向算「报酬 / 风险」。

    **只由服务端算**：前端不做派生计算（`AGENTS.md` §6），同一个数值只能有一套算法。
    方向取 `action`：`open_short` 为空头；`add` / `reduce` / `close` 沿用当前持仓方向
    （空头持仓加仓时止损在上方）；其余按多头。

    任一端缺失、风险或报酬不为正时返回 `None`——此时无法给出有意义的比值，不编一个数。
    """

    if stop_price is None or target_price is None:
        return None
    if entry_low is not None and entry_high is not None:
        entry = (entry_low + entry_high) / 2
    else:
        entry = entry_low if entry_low is not None else entry_high
    if entry is None:
        return None
    short = action == "open_short" or (action in _POSITION_ACTIONS and position_side == "short")
    risk = stop_price - entry if short else entry - stop_price
    reward = entry - target_price if short else target_price - entry
    if risk <= 0 or reward <= 0:
        return None
    return (reward / risk).quantize(_RISK_REWARD_QUANT, rounding=ROUND_HALF_UP)


def generate_advice(
    *,
    inst_id: str,
    bar: str,
    template_id: str,
    force: bool,
    transport: Any = None,
) -> InstrumentAdvice:
    """生成（或从缓存取回）一条分析建议。

    `force=true` 时跳过缓存重新调模型；否则同一 `(inst_id, bar, prompt_hash)` 命中
    落库结果，`cached=true` 且不调模型。`transport` 供测试注入，生产路径留空。
    """

    canonical = Timeframe.parse(bar).value
    template = advice_template(template_id)
    instrument = get_instrument(inst_id.strip())
    if instrument is None:
        raise NotFound(f"未找到标的 {inst_id}")

    moment = datetime.now(UTC).replace(microsecond=0)
    bars = load_window(instrument, canonical, moment, template.bars_count)
    anchor, as_of = _analysis_anchor(bars, canonical)
    news = recent_for_instrument(instrument.symbol, limit=NEWS_LIMIT)
    position = _position_context(instrument.symbol)
    variables = _variables(instrument, canonical, as_of, template, bars, news, position)
    rendered = render_template(template, variables)
    digest = prompt_hash(rendered)

    if not force:
        cached = _cached(instrument.symbol, canonical, digest)
        if cached is not None:
            return _from_row(cached, cached=True)

    started = time.perf_counter()
    exchange = chat_exchange(
        [
            {"role": "system", "content": rendered.system},
            {"role": "user", "content": rendered.user},
        ],
        temperature=0.2,
        transport=transport,
    )
    elapsed_ms = round((time.perf_counter() - started) * 1000)
    decision = validate_advice(
        exchange.reply,
        has_position=position.side != "flat",
        news_count=len(news),
    )
    if decision.warnings:
        # 降级是「模型给了不合规的建议、服务端改成了别的」：落库的表只有最终结论，
        # 事后要统计「被降级过多少次」只能靠这条日志，因此它必须带够定位信息。
        logger.warning(
            "分析建议被降级：%s %s %s",
            instrument.symbol,
            canonical,
            ", ".join(decision.warnings),
        )
    generated_at = datetime.now(UTC).replace(microsecond=0)
    row = _persist(
        inst_id=instrument.symbol,
        bar=canonical,
        prompt_hash=digest,
        template=template,
        as_of=as_of,
        generated_at=generated_at,
        model=exchange.model,
        elapsed_ms=elapsed_ms,
        decision=decision,
        news=_resolve_news(decision.news_refs, news),
        news_count=len(news),
        context=_context(variables, position),
        last=anchor.close,
    )
    return _from_row(row, cached=False)


def _analysis_anchor(bars: Sequence[Bar], bar: str) -> tuple[Bar, datetime]:
    """分析依据：最后一根**已完结** K 线，以及它的收盘时刻。

    分析时点取这根 K 线的边界，不是墙上时间：用墙上时间每次刷新都会换一个
    `prompt_hash`，缓存永远命中不了，「同一输入必然同一结论」也就无从谈起。行情
    没变时提示词逐字相同；新的一根收盘后自然换新 hash。
    """

    confirmed = [candle for candle in bars if candle.confirm]
    if not confirmed:
        raise DataUnavailable(f"该标的还没有已完结的 {bar} K 线，无法分析")
    anchor = confirmed[-1]
    return anchor, anchor.open_time + timedelta(seconds=bar_seconds(bar))


def _variables(
    instrument: Instrument,
    bar: str,
    as_of: datetime,
    template: AgentTemplate,
    bars: Sequence[Bar],
    news: Sequence[NewsItem],
    position: PositionContext,
) -> dict[str, str]:
    """渲染变量：复用 1041 的构造器，只替换契约正文并补上新闻表。"""

    variables = build_variables(
        [candle for candle in bars if candle.confirm],
        meta=instrument_meta(instrument, bar),
        position=position,
        conventions=conventions_from_settings(read_settings()),
        as_of=as_of,
        bars_count=template.bars_count,
    )
    variables["contract"] = ADVICE_CONTRACT_TEXT
    variables["news_table"] = _news_table(news)
    return variables


def _news_table(news: Sequence[NewsItem]) -> str:
    """新闻表：一行一条「编号 日期 标题」，没有新闻时给短横。"""

    if not news:
        return MISSING_TEXT
    return "\n".join(
        f"{index} {_news_date(item)} {item.title}" for index, item in enumerate(news, start=1)
    )


def _news_date(item: NewsItem) -> str:
    """新闻日期：只给日期，不带时刻——提示词里不需要秒级精度。"""

    if item.published_at is None:
        return MISSING_TEXT
    return item.published_at.astimezone(UTC).date().isoformat()


def _resolve_news(indexes: Sequence[int], news: Sequence[NewsItem]) -> tuple[AdviceNewsRef, ...]:
    """把模型给的编号换成新闻明细；编号越界在 `validate_advice` 里已经丢掉。"""

    return tuple(
        AdviceNewsRef(
            index=index,
            title=news[index - 1].title,
            url=news[index - 1].url,
            published=None
            if news[index - 1].published_at is None
            else news[index - 1].published_at.astimezone(UTC).date().isoformat(),
        )
        for index in indexes
    )


def _context(variables: dict[str, str], position: PositionContext) -> AdviceContext:
    return AdviceContext(
        last=variables["last_close"],
        atr20=variables["atr20"],
        ma20=variables["ma20"],
        rsi14=variables["rsi14"],
        position_side=position.side or "flat",
        position_qty=variables["position_qty"],
    )


def _position_context(inst_id: str) -> PositionContext:
    """当前持仓语境：交易所快照与手动持仓合并到**这一个标的**。

    只按精确 `inst_id` 过滤，不跨形态合并。分析问的是「这个标的该怎么办」，而现货
    `XAAPL-USDT` 与永续 `AAPL-USDT-SWAP` 的标识、数量单位与交易规则分别维护（项目约定），
    把两条腿并进同一个 `position_qty` 会让「已持 0.63」这个数字无从核对。同一标的的多条
    持仓行（对冲模式的 long / short、手动记账）才合并：按数量净额判方向、按绝对数量加权
    算成本。没有持仓时给空仓，数量为 0——`flat` 与「有仓但数量为 0」是同一件事。
    """

    legs: list[tuple[Decimal, Decimal]] = []
    unrealized = _ZERO
    for item in exchange_positions().items:
        if item.inst_id != inst_id:
            continue
        legs.append((_signed_quantity(item.pos_side, item.size), item.avg_px))
        unrealized += item.upl or _ZERO
    for manual in list_open_manual_positions():
        if manual.inst_id != inst_id:
            continue
        signed = manual.quantity if manual.side == "long" else -manual.quantity
        legs.append((signed, manual.avg_cost))
        unrealized += manual.unrealized_pnl or _ZERO
    equity = account_summary().equity
    net = sum((quantity for quantity, _ in legs), _ZERO)
    if net == 0:
        return PositionContext(equity=equity)
    total = sum((abs(quantity) for quantity, _ in legs), _ZERO)
    avg_cost = (
        sum((abs(quantity) * cost for quantity, cost in legs), _ZERO) / total
        if total != 0
        else None
    )
    return PositionContext(
        side="long" if net > 0 else "short",
        qty=abs(net),
        avg_cost=avg_cost,
        unrealized_pnl=unrealized,
        equity=equity,
    )


def _signed_quantity(pos_side: str, size: Decimal) -> Decimal:
    """交易所持仓的方向：`short` 取负，其余（`long` / `net`）按原值。"""

    return -size if pos_side == "short" else size


def _cached(inst_id: str, bar: str, prompt_hash_value: str) -> InstrumentAdviceRow | None:
    """按缓存键取一条落库结果；没有就返回 `None`。"""

    statement = select(InstrumentAdviceRow).where(
        InstrumentAdviceRow.inst_id == inst_id,
        InstrumentAdviceRow.bar == bar,
        InstrumentAdviceRow.prompt_hash == prompt_hash_value,
    )
    with session_scope() as session:
        return session.scalars(statement).one_or_none()


def _persist(
    *,
    inst_id: str,
    bar: str,
    prompt_hash: str,
    template: AgentTemplate,
    as_of: datetime,
    generated_at: datetime,
    model: str,
    elapsed_ms: int,
    decision: AdviceDecision,
    news: tuple[AdviceNewsRef, ...],
    news_count: int,
    context: AdviceContext,
    last: Decimal,
) -> InstrumentAdviceRow:
    """写入一条建议；同一缓存键已存在时覆盖（`force=true` 的路径）。"""

    values = {
        "id": "adv_" + uuid4().hex[:24],
        "inst_id": inst_id,
        "bar": bar,
        "prompt_hash": prompt_hash,
        "template_id": template.id,
        "template_version": template.version,
        "as_of": as_of,
        "generated_at": generated_at,
        "model": model,
        "elapsed_ms": elapsed_ms,
        "news_count": news_count,
        "entry_status": entry_status(last, decision.entry_low, decision.entry_high),
        "news_refs": _json(_news_payload(news)),
        "context": _json(_context_payload(context)),
        "response_raw": decision.raw,
    }
    # 缓存键（`inst_id` / `bar` / `prompt_hash`）与主键不参与更新：命中的是同一份输入。
    mutable = {
        key: value
        for key, value in values.items()
        if key not in {"id", "inst_id", "bar", "prompt_hash"}
    }
    statement = (
        postgresql_insert(InstrumentAdviceRow)
        .values(**values)
        .on_conflict_do_update(constraint="uq_instrument_advices_cache", set_=mutable)
        .returning(InstrumentAdviceRow)
    )
    with session_scope() as session:
        return session.scalars(statement).one()


def _from_row(row: InstrumentAdviceRow, *, cached: bool) -> InstrumentAdvice:
    """落库行 → 领域视图；结构化建议从原文重新校验，不另存一份解析结果。"""

    news = _news_from_payload(json.loads(row.news_refs))
    context = _context_from_payload(json.loads(row.context))
    decision = validate_advice(
        row.response_raw,
        has_position=context.position_side != "flat",
        news_count=row.news_count,
    )
    return InstrumentAdvice(
        inst_id=row.inst_id,
        bar=row.bar,
        as_of=row.as_of,
        decision=decision,
        entry_status=row.entry_status,
        risk_reward=risk_reward(
            decision.action,
            decision.entry_low,
            decision.entry_high,
            decision.stop_price,
            decision.target_price,
            context.position_side,
        ),
        news_refs=news,
        context=context,
        model=row.model,
        elapsed_ms=row.elapsed_ms,
        cached=cached,
        generated_at=row.generated_at,
    )


def _news_payload(news: Sequence[AdviceNewsRef]) -> list[dict[str, Any]]:
    return [
        {"index": item.index, "title": item.title, "url": item.url, "published": item.published}
        for item in news
    ]


def _news_from_payload(payload: Sequence[dict[str, Any]]) -> tuple[AdviceNewsRef, ...]:
    return tuple(
        AdviceNewsRef(
            index=int(item["index"]),
            title=str(item["title"]),
            url=str(item["url"]),
            published=None if item.get("published") is None else str(item["published"]),
        )
        for item in payload
    )


def _context_payload(context: AdviceContext) -> dict[str, str]:
    return {
        "last": context.last,
        "atr20": context.atr20,
        "ma20": context.ma20,
        "rsi14": context.rsi14,
        "position_side": context.position_side,
        "position_qty": context.position_qty,
    }


def _context_from_payload(payload: dict[str, str]) -> AdviceContext:
    return AdviceContext(
        last=payload["last"],
        atr20=payload["atr20"],
        ma20=payload["ma20"],
        rsi14=payload["rsi14"],
        position_side=payload["position_side"],
        position_qty=payload["position_qty"],
    )


def _json(payload: Any) -> str:
    """紧凑 JSON：同一份内容必然同一串字符，便于逐字比对与排障。"""

    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
