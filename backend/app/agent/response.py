"""模型响应的结构化校验与降级。

一次坏响应不得中断整轮回测：每条规则各自降级、各自记一条 warning，调用方按
`response_status` 与 `warnings` 落库统计，不需要再从原文里猜发生了什么。本模块是
纯函数，不写库、不调模型、不留全局状态。

## 六条规则（`warnings` 里对应名字）

| 情况 | 结果 | warning |
| --- | --- | --- |
| JSON 解析失败 / 不是对象 | 降级 `hold` | `parse_error` |
| `action` 不在白名单 | 降级 `hold` | `invalid_action` |
| `weight` 越界 | 截断到 [0,1] | `clamped_weight` |
| `target_price` / `stop_price` 与方向矛盾 | 两个价位全部丢弃 | `invalid_levels` |
| `reason` 超长 | 截断到 200 字 | `truncated_reason` |
| 缺字段 | 按字段给默认值 | `missing_<字段>` / `invalid_<字段>` |

`invalid_levels` **不丢弃 action**：仓位决策仍然有效，只是不设止盈止损。`hold` 不检查
价位方向——不动仓的决策里谈目标价没有意义，保留原值仅供事后追查。

## 分析建议（`validate_advice`）

分析建议与回测决策共用同一份 JSON 解析与数值读取，但**解析失败不降级**：建议卡要么
给出完整结论，要么明确失败（`UpstreamError`，页面显示「分析失败，可重试」）。把解析
失败说成「观望」是用一条编造的结论掩盖故障。其余各项仍逐条降级并记 warning，其中
「有持仓时给了 `open_*`」降级为 `hold`（`position_context_ignored`）——动作必须带持仓
语境，否则用户照做等于再开第二个仓。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core import UpstreamError

__all__ = [
    "ACTIONS",
    "ACTION_HOLD",
    "ADVICE_ACTIONS",
    "MAX_ADVICE_REASONS",
    "MAX_ADVICE_REASON_LENGTH",
    "MAX_REASON_LENGTH",
    "POSITION_ACTIONS",
    "SENTIMENTS",
    "AdviceDecision",
    "AgentDecision",
    "validate_advice",
    "validate_response",
]

#: `action` 的白名单；大小写不敏感，输出统一成小写。
ACTIONS = ("buy", "sell", "hold")
ACTION_HOLD = "hold"
#: `reason` 的字数上限（按字符数，不按字节）。
MAX_REASON_LENGTH = 200

_ZERO = Decimal(0)
_ONE = Decimal(1)
_ACTION_ORDER = frozenset(ACTIONS)


@dataclass(frozen=True, slots=True)
class AgentDecision:
    """一次响应校验后的结构化决策。

    `raw` 保留模型原文（调用方按需截断落库）：解析失败时它是唯一能复盘的内容。
    `response_status` 只表达「这批字段还能不能用」的三态（`ok` / `parse_error` /
    `invalid_action`），其余降级都不改变状态，只进 `warnings`。
    """

    action: str
    weight: Decimal
    target_price: Decimal | None
    stop_price: Decimal | None
    confidence: Decimal | None
    reason: str
    response_status: str
    warnings: tuple[str, ...]
    raw: str


def validate_response(raw: str, *, last_price: Decimal | None = None) -> AgentDecision:
    """把一段模型回复校验成决策；任何一项不合法都只降级这一项。

    `last_price` 是当前价（最近一根收盘价）。给了它才能检查「目标价 / 止损价落在
    进场价的哪一侧」；不给就只能检查目标价与止损价的相对方向。
    """

    text = raw if isinstance(raw, str) else ""
    payload = _parse(text)
    if payload is None:
        return _degraded(text, "parse_error", "parse_error")

    warnings: list[str] = []
    status = "ok"

    action = payload.get("action")
    if isinstance(action, str) and action.strip().lower() in _ACTION_ORDER:
        action = action.strip().lower()
    else:
        action = ACTION_HOLD
        status = "invalid_action"
        warnings.append("invalid_action")

    weight = _clamp_field(_number_field(payload, "weight", warnings), warnings, "clamped_weight")
    if weight is None:
        weight = _ZERO
    confidence = _clamp_field(
        _number_field(payload, "confidence", warnings), warnings, "clamped_confidence"
    )

    target = _level_field(payload, "target_price", warnings)
    stop = _level_field(payload, "stop_price", warnings)
    if (
        action != ACTION_HOLD
        and (target is not None or stop is not None)
        and not _levels_consistent(action, last_price, target, stop)
    ):
        target = None
        stop = None
        warnings.append("invalid_levels")

    reason = payload.get("reason")
    if not isinstance(reason, str):
        reason = ""
        warnings.append("missing_reason")
    elif len(reason) > MAX_REASON_LENGTH:
        reason = reason[:MAX_REASON_LENGTH]
        warnings.append("truncated_reason")

    return AgentDecision(
        action=action,
        weight=weight,
        target_price=target,
        stop_price=stop,
        confidence=confidence,
        reason=reason,
        response_status=status,
        warnings=tuple(warnings),
        raw=text,
    )


def _parse(text: str) -> Mapping[str, Any] | None:
    """严格解析成 JSON 对象；解析失败、不是对象、或空串都返回 `None`。"""

    try:
        payload = json.loads(text.strip())
    except (ValueError, TypeError):
        return None
    return payload if isinstance(payload, Mapping) else None


def _degraded(text: str, status: str, warning: str) -> AgentDecision:
    return AgentDecision(
        action=ACTION_HOLD,
        weight=_ZERO,
        target_price=None,
        stop_price=None,
        confidence=None,
        reason="",
        response_status=status,
        warnings=(warning,),
        raw=text,
    )


def _number_field(payload: Mapping[str, Any], key: str, warnings: list[str]) -> Decimal | None:
    """取一个数值字段；缺失记 `missing_*`，类型或格式不对记 `invalid_*`。"""

    value = payload.get(key)
    if value is None:
        warnings.append(f"missing_{key}")
        return None
    number = _number(value)
    if number is None:
        warnings.append(f"invalid_{key}")
    return number


def _level_field(payload: Mapping[str, Any], key: str, warnings: list[str]) -> Decimal | None:
    """取一个价位字段；缺失或不是正数都算「没有这一项」。

    价位缺失不记 warning：不设止盈止损是合法决策，不是降级；只有「写了但写坏」
    才需要标出来。
    """

    value = payload.get(key)
    if value is None:
        return None
    number = _number(value)
    if number is None or number <= 0:
        warnings.append(f"invalid_{key}")
        return None
    return number


def _number(value: Any) -> Decimal | None:
    """把 JSON 里的数值或数值字符串转成 `Decimal`；`bool`、非有限值一律不认。"""

    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        return None
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() else None


def _clamp(value: Decimal) -> Decimal:
    return min(max(value, _ZERO), _ONE)


def _clamp_field(value: Decimal | None, warnings: list[str], warning: str) -> Decimal | None:
    """把 [0,1] 之外的取值截断并记一条降级；缺失值原样返回 `None`。"""

    if value is None:
        return None
    clamped = _clamp(value)
    if clamped != value:
        warnings.append(warning)
    return clamped


def _levels_consistent(
    action: str,
    last_price: Decimal | None,
    target: Decimal | None,
    stop: Decimal | None,
) -> bool:
    """价位与 action 方向是否一致：买 `target > 进场 > stop`，卖反之。

    没有当前价时退一步只比两个价位：买要 `target > stop`，卖要 `target < stop`。
    只有一个价位时，只要它落在正确的一侧就通过。
    """

    if target is not None and stop is not None:
        if action == "buy" and target <= stop:
            return False
        if action == "sell" and target >= stop:
            return False
    if last_price is None:
        return True
    if action == "buy":
        return not (
            (stop is not None and stop >= last_price)
            or (target is not None and target <= last_price)
        )
    return not (
        (stop is not None and stop <= last_price) or (target is not None and target >= last_price)
    )


# ---------------------------------------------------------------- 分析建议
#
# 分析建议（`POST /api/instruments/{inst_id}/advice`）的字段与回测决策不同：动作是
# `open_long` / `open_short` / `add` / `reduce` / `close` / `hold`，还带入場区间与情绪。
# 它与回测决策**共用同一个 JSON 解析与数值读取**（`_parse` / `_number` /
# `_level_field`），不另写一份解析——两份解析迟早会对同一个坏响应给出不同结论。
#
# 与回测决策的一处关键差异：**解析失败不降级成 `hold`**。建议卡要么给出完整结论，要么
# 明确失败（`UpstreamError`，页面显示「分析失败，可重试」）；把解析失败说成「观望」是在
# 用一条编造的结论掩盖故障。

#: 建议里的动作白名单。有持仓时只允许 `POSITION_ACTIONS` 里的四个。
ADVICE_ACTIONS = ("open_long", "open_short", "add", "reduce", "close", "hold")
#: 有持仓时允许的动作：动作必须带持仓语境，否则用户照做等于再开第二个仓。
POSITION_ACTIONS = ("add", "reduce", "close", "hold")
#: 情绪三态；没有新闻时必须是 `None`（不许凭空推断）。
SENTIMENTS = ("bullish", "neutral", "bearish")
#: 单条理由与理由条数的上限：提示词与响应都按这个长度约束。
MAX_ADVICE_REASON_LENGTH = 200
MAX_ADVICE_REASONS = 5
_ADVICE_HOLD = "hold"
_NEGATIVE_ONE = Decimal(-1)


@dataclass(frozen=True, slots=True)
class AdviceDecision:
    """一次建议校验后的结构化结果。

    `warnings` 记录每一项降级（`invalid_action` / `position_context_ignored` /
    `clamped_confidence` / `invalid_entry_range` / `invalid_sentiment` /
    `truncated_reasons` / `invalid_news_refs`），调用方按它统计，不需要从原文里猜。
    """

    action: str
    confidence: Decimal | None
    entry_low: Decimal | None
    entry_high: Decimal | None
    stop_price: Decimal | None
    target_price: Decimal | None
    sentiment: str | None
    sentiment_score: Decimal | None
    reasons: tuple[str, ...]
    news_refs: tuple[int, ...]
    warnings: tuple[str, ...]
    raw: str


def validate_advice(
    raw: str,
    *,
    has_position: bool,
    news_count: int,
) -> AdviceDecision:
    """把一段模型回复校验成建议；无法解析时抛 `UpstreamError`。

    `has_position` 决定动作白名单（有仓时 `open_*` 降级为 `hold`），`news_count` 是
    提示词里给出的新闻条数：`news_refs` 只保留 `1..news_count` 里的编号，没有新闻时
    情绪字段一律置空。
    """

    payload = _parse(raw if isinstance(raw, str) else "")
    if payload is None:
        raise UpstreamError("模型返回的内容不是合法的 JSON 对象")

    warnings: list[str] = []
    action = _advice_action(payload.get("action"), has_position, warnings)
    confidence = _clamp_field(
        _number_field(payload, "confidence", warnings), warnings, "clamped_confidence"
    )
    entry_low, entry_high = _entry_range(payload, warnings)
    stop_price = _level_field(payload, "stop_price", warnings)
    target_price = _level_field(payload, "target_price", warnings)
    sentiment, sentiment_score = _sentiment(payload, news_count, warnings)
    reasons = _reasons(payload.get("reasons"), warnings)
    news_refs = _news_refs(payload.get("news_refs"), news_count, warnings)

    return AdviceDecision(
        action=action,
        confidence=confidence,
        entry_low=entry_low,
        entry_high=entry_high,
        stop_price=stop_price,
        target_price=target_price,
        sentiment=sentiment,
        sentiment_score=sentiment_score,
        reasons=reasons,
        news_refs=news_refs,
        warnings=tuple(warnings),
        raw=raw if isinstance(raw, str) else "",
    )


def _advice_action(value: Any, has_position: bool, warnings: list[str]) -> str:
    """动作必须在白名单里；有持仓时 `open_*` 降级为 `hold` 并记一条 warning。"""

    action = value.strip().lower() if isinstance(value, str) else ""
    if action not in ADVICE_ACTIONS:
        warnings.append("invalid_action")
        return _ADVICE_HOLD
    if has_position and action not in POSITION_ACTIONS:
        # 有仓时给「开多」等于让用户再开一个仓：降级为观望，并留下证据。
        warnings.append("position_context_ignored")
        return _ADVICE_HOLD
    return action


def _entry_range(
    payload: Mapping[str, Any], warnings: list[str]
) -> tuple[Decimal | None, Decimal | None]:
    """入场区间：两个价位都必须是正数且下沿不大于上沿，否则整体丢弃。"""

    low = _level_field(payload, "entry_low", warnings)
    high = _level_field(payload, "entry_high", warnings)
    if low is None or high is None:
        return None, None
    if low > high:
        warnings.append("invalid_entry_range")
        return None, None
    return low, high


def _sentiment(
    payload: Mapping[str, Any], news_count: int, warnings: list[str]
) -> tuple[str | None, Decimal | None]:
    """情绪只在有新闻时成立；没有新闻时两个字段一律置空，不采信模型的自述。"""

    if news_count <= 0:
        return None, None
    raw = payload.get("sentiment")
    sentiment = raw.strip().lower() if isinstance(raw, str) else ""
    if sentiment not in SENTIMENTS:
        warnings.append("invalid_sentiment")
        return None, None
    score = _number(payload.get("sentiment_score"))
    if score is None:
        return sentiment, None
    clamped = min(max(score, _NEGATIVE_ONE), _ONE)
    if clamped != score:
        warnings.append("clamped_sentiment_score")
    return sentiment, clamped


def _reasons(value: Any, warnings: list[str]) -> tuple[str, ...]:
    """理由：只收字符串，逐条截断到上限，最多 `MAX_ADVICE_REASONS` 条。"""

    if not isinstance(value, list):
        if value is not None:
            warnings.append("invalid_reasons")
        return ()
    reasons: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = " ".join(item.split())
        if not text:
            continue
        if len(text) > MAX_ADVICE_REASON_LENGTH:
            text = text[:MAX_ADVICE_REASON_LENGTH]
            warnings.append("truncated_reasons")
        reasons.append(text)
        if len(reasons) >= MAX_ADVICE_REASONS:
            break
    return tuple(reasons)


def _news_refs(value: Any, news_count: int, warnings: list[str]) -> tuple[int, ...]:
    """新闻编号：只保留提示词里真实给出过的编号，去重并升序。"""

    if news_count <= 0:
        return ()
    if not isinstance(value, list):
        if value is not None:
            warnings.append("invalid_news_refs")
        return ()
    indexes: list[int] = []
    for item in value:
        if isinstance(item, bool) or not isinstance(item, int):
            warnings.append("invalid_news_refs")
            continue
        if not 1 <= item <= news_count:
            warnings.append("invalid_news_refs")
            continue
        if item not in indexes:
            indexes.append(item)
    return tuple(sorted(indexes))
