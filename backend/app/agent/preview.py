"""模板预览与模板存储：读模板、读已落库行情，渲染一次提示词。

预览是**只读**路径：模板走设置域的非写入读取（表里没有记录时用默认文档，不插入），
K 线只读已落库的蜡烛，不调模型、不写入任何表。响应里的 `model_calls` / `db_writes`
因此恒为 0，QA 可以直接断言这两个字段。

模板的写入（保存）也在这里：校验由 `app.agent.prompt` 的纯函数完成，本模块只负责
版本号决策与落设置文档。版本号只在内容真正变化时 +1，历史决策记录才能对应到
「当时用的那一版」。
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.agent.prompt import (
    DEFAULT_STOP_MULT,
    DEFAULT_TEMPLATE,
    DEFAULT_TP_MULT,
    AgentTemplate,
    InstrumentMeta,
    PositionContext,
    RenderedPrompt,
    RiskConventions,
    build_variables,
    normalize_template,
    prompt_hash,
    render_template,
    template_from_store,
    template_to_store,
)
from app.core import Bar, NotFound, Timeframe, ValidationError
from app.instrument import Instrument, display_symbol, get_instrument
from app.market import load_candles, resolve_candle_source
from app.settings import SettingsRecord, read_settings, save_settings
from app.shared import bar_seconds

__all__ = [
    "INDICATOR_LOOKBACK_BARS",
    "PromptPreview",
    "get_template",
    "list_templates",
    "render_preview",
    "save_template",
]

#: 指标热身长度：MA60 需要 60 根、MACD 需要 34 根，留足余量才能让指标有值。
INDICATOR_LOOKBACK_BARS = 120
#: 多取一倍的根数再截取：停牌、缺口会让「按根数 × 周期」算出的起点落在更近的位置。
_LOOKBACK_MULTIPLIER = 2
#: 设置文档里没写单笔权重上限时的兜底百分比。
_FALLBACK_WEIGHT_PERCENT = Decimal("35")
_ONE_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class PromptPreview:
    """一次预览的结果：最终文本、变量值、hash 与两段耗时（取数 / 渲染分开计）。"""

    template: AgentTemplate
    rendered: RenderedPrompt
    variables: Mapping[str, str]
    prompt_hash: str
    inst_id: str
    bar: str
    as_of: datetime
    fetch_ms: int
    render_ms: int


def list_templates() -> tuple[AgentTemplate, ...]:
    """设置文档里的模板表；表为空时给内置默认模板（用户没维护过也能量出提示词）。"""

    return _templates_of(read_settings())


def get_template(template_id: str) -> AgentTemplate:
    """按标识取一份模板；不存在按 `NotFound`（404）报错，不悄悄退回默认模板。"""

    return _pick(list_templates(), template_id)


def save_template(
    *,
    template_id: str,
    name: str,
    system: str,
    user: str,
    bars_count: int,
) -> AgentTemplate:
    """保存一份模板；写了未定义的变量时抛 `ValidationError`（400，带变量名）。

    版本号只在内容真正变化时 +1：同样的正文重复保存返回原版本，不制造一堆内容相同的
    历史版本。

    注意：设置文档里一张模板都没有时，读取侧会给出内置默认模板；第一次保存会把这张
    默认模板一并写进设置文档（之后代码侧更新默认模板对该用户不再生效）。这是有意的：
    「用户没有模板」和「用户把模板删光了」都无法与「用内置默认」区分，固化一次之后
    行为就只由设置文档决定。
    """

    current = list(list_templates())
    existing = next((item for item in current if item.id == template_id.strip()), None)
    candidate = normalize_template(
        template_id=template_id,
        name=name,
        system=system,
        user=user,
        bars_count=bars_count,
    )
    version = 1
    if existing is not None:
        version = existing.version + (1 if _content(candidate) != _content(existing) else 0)
    saved = replace(candidate, version=version)
    ordered = [saved if item.id == saved.id else item for item in current]
    if not any(item.id == saved.id for item in current):
        ordered.append(saved)
    save_settings(agent={"templates": [template_to_store(item) for item in ordered]})
    return saved


def render_preview(
    *,
    template_id: str,
    inst_id: str,
    bar: str,
    as_of: datetime,
    position: PositionContext | None = None,
) -> PromptPreview:
    """渲染一次提示词：读模板与已落库 K 线，不调模型、不写库。"""

    if as_of.tzinfo is None:
        raise ValidationError("as_of 必须带时区")
    canonical = Timeframe.parse(bar).value
    # K 线时间边界精确到秒（`to_epoch` 不接受小数秒）：`as_of` 先落到整秒，
    # 比它晚的那根依然被 `open_time <= as_of` 挡住。
    moment = as_of.astimezone(UTC).replace(microsecond=0)

    started = time.perf_counter()
    settings = read_settings()
    template = _template_in(settings, template_id)
    instrument = get_instrument(inst_id)
    if instrument is None:
        raise NotFound(f"未找到标的 {inst_id}")
    bars = _load_window(instrument, canonical, moment, template.bars_count)
    fetch_ms = _elapsed_ms(started)

    started = time.perf_counter()
    variables = build_variables(
        [candle for candle in bars if candle.confirm],
        meta=_meta(instrument, canonical),
        position=position or PositionContext(),
        conventions=_conventions(settings),
        as_of=moment,
        bars_count=template.bars_count,
    )
    rendered = render_template(template, variables)
    digest = prompt_hash(rendered)
    render_ms = _elapsed_ms(started)
    return PromptPreview(
        template=template,
        rendered=rendered,
        variables=variables,
        prompt_hash=digest,
        inst_id=instrument.symbol,
        bar=canonical,
        as_of=moment,
        fetch_ms=fetch_ms,
        render_ms=render_ms,
    )


def _templates_of(settings: SettingsRecord) -> tuple[AgentTemplate, ...]:
    """把设置文档里的模板表还原成模板；空表或全部坏行时退回内置默认模板。"""

    raw = settings.agent.get("templates")
    if not isinstance(raw, list):
        return (DEFAULT_TEMPLATE,)
    templates = [
        template for template in (template_from_store(item) for item in raw) if template is not None
    ]
    return tuple(templates) if templates else (DEFAULT_TEMPLATE,)


def _pick(templates: Sequence[AgentTemplate], template_id: str) -> AgentTemplate:
    wanted = template_id.strip()
    for template in templates:
        if template.id == wanted:
            return template
    raise NotFound(f"未找到提示词模板 {wanted}")


def _template_in(settings: SettingsRecord, template_id: str) -> AgentTemplate:
    """在一份已读到的设置里找模板；与 `get_template` 同一口径，只是不再读一次库。"""

    return _pick(_templates_of(settings), template_id)


def _load_window(
    instrument: Instrument,
    bar: str,
    as_of: datetime,
    bars_count: int,
) -> Sequence[Bar]:
    """读截至 `as_of` 的 K 线窗口：来源按标的类别解析，起点按指标热身长度倒推。

    `end` 取 `as_of` 之后 1 秒：半开窗口因此包含 `open_time == as_of` 的那一根，又严格
    排除更晚的根（最短周期 1m，下一根至少晚 60 秒）。多取一倍根数再由 `build_variables`
    截取，缺口与停牌不会让指标失去热身数据。
    """

    step = timedelta(seconds=bar_seconds(bar))
    lookback = max(bars_count, INDICATOR_LOOKBACK_BARS) * _LOOKBACK_MULTIPLIER
    return load_candles(
        instrument.symbol,
        bar,
        start=as_of - step * lookback,
        end=as_of + timedelta(seconds=1),
        source=resolve_candle_source(instrument, bar),
    )


def _meta(instrument: Instrument, bar: str) -> InstrumentMeta:
    return InstrumentMeta(
        inst_id=instrument.symbol,
        display_symbol=display_symbol(instrument),
        inst_type=instrument.inst_type,
        bar=bar,
        quote_ccy=instrument.quote_currency,
    )


def _conventions(settings: SettingsRecord) -> RiskConventions:
    """风控约定来自设置文档的 `risk` 分组；读不到就用默认值。"""

    percent = _decimal(settings.risk.get("max_single_instrument_weight_pct"))
    weight = (percent if percent is not None else _FALLBACK_WEIGHT_PERCENT) / _ONE_HUNDRED
    return RiskConventions(
        max_weight=weight,
        default_stop_mult=DEFAULT_STOP_MULT,
        default_tp_mult=DEFAULT_TP_MULT,
    )


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        return Decimal(str(value).strip())
    except InvalidOperation:
        return None


def _content(template: AgentTemplate) -> tuple[str, str, str, int]:
    return (template.name, template.system, template.user, template.bars_count)


def _elapsed_ms(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)
