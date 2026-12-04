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
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

__all__ = [
    "ACTIONS",
    "ACTION_HOLD",
    "MAX_REASON_LENGTH",
    "AgentDecision",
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
