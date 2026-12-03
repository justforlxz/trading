"""把策略版本的条件规则求值成回测的逐时点目标组合。

回测的信号来源只有一份：版本里的 `rule_json`。本模块把「进场条件成立 / 出场条件成立」
翻译成「该标的这条腿想拿多少权重」，求值本身仍走 `app.strategy.conditions.signal_series`，
不在这里重写比较、穿越或指标计算。

## 时序

条件在第 i 根 K 线上求值，产出 `as_of` 等于第 i 根 `open_time` 的目标组合。回测执行
引擎按「上一根的目标在下一根成交」调仓（`app.backtest.engine` 的 `next_open` 语义），
因此进场信号出现在第 i 根时，成交落在第 i+1 根开盘。这是执行引擎既有的时序，本模块
不改变它，也不提前一根去「对齐」信号。

## 状态

每个标的独立维护「是否持有」这一个状态：

- 进场条件成立 → 持有，腿的目标权重取 `position_sizing.weight`；未配置时按单腿满仓
  （1），随后仍受请求里的 `weight_cap` 约束。
- 出场条件成立 → 不持有，该时点的目标组合没有腿（等价于「该时点不持仓」）。
- 同一根上进场与出场同时成立 → 按出场处理（先离场，等下一次进场信号再建仓）。
- 进场条件不成立且已持有 → 继续持有；条件只表达「什么时候进、什么时候出」，不表达
  「持有多少根」。

## 方向

腿的方向由版本的 `direction` 决定：`long_only` 做多、`short_only` 做空。`long_short`
本轮按做多处理——规则里只有一组进场条件，没有「做空的进场条件」这个字段，凭空把同一
组条件反过来当空头信号是另一套语义，不在本单范围内。需要多空两个方向时，先扩展规则
结构（`rule_json` 增加做空进场条件），再由本模块接上。

## 范围外

`exit.take_profit_pct` / `exit.stop_loss_pct` / `exit.reverse_signal` 与
`position_sizing.max_positions` 仍未参与计算：它们只被校验、被保存，不影响目标组合。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from app.core import Bar, ValidationError
from app.strategy.conditions import signal_series
from app.strategy.target import TargetLeg, TargetPortfolio

__all__ = ["DEFAULT_WEIGHT", "condition_targets"]

#: 未配置 `position_sizing.weight` 时的腿权重：单腿满仓，随后由请求里的上限压住。
DEFAULT_WEIGHT = Decimal(1)

#: 版本方向 → 进场信号成立时这条腿的方向。`long_short` 的取值见模块文档「方向」段。
_SIDES: dict[str, str] = {"long_only": "long", "short_only": "short", "long_short": "long"}

#: 目标腿上的依据：复盘时能看出这条腿是条件进场产生的，不是模板给的权重。
_REASON = "条件进场"


def condition_targets(
    rule: Mapping[str, Any],
    bars: Sequence[Bar],
    *,
    product_key: str,
) -> tuple[TargetPortfolio, ...]:
    """按一份已规范化的规则，逐根产出该标的的目标组合。

    `rule` 是 `app.strategy.rules.normalize_rule` 的结果（`entry` / `exit` / `direction`
    与可选的 `position_sizing`）；`bars` 是本次运行窗口内该标的的 K 线，顺序即时间轴。
    返回序列与 `bars` 等长，每个时点一份目标组合。
    """

    entry = signal_series(rule["entry"], bars)
    exit_ = signal_series(rule["exit"], bars)
    side = _side(rule.get("direction"))
    weight = _weight(rule.get("position_sizing"))

    targets: list[TargetPortfolio] = []
    held = False
    for bar, open_now, close_now in zip(bars, entry, exit_, strict=True):
        if close_now:
            held = False
        elif open_now:
            held = True
        legs = (
            (TargetLeg(product_key=product_key, side=side, target_weight=weight, reason=_REASON),)
            if held
            else ()
        )
        targets.append(TargetPortfolio(as_of=bar.open_time, legs=legs))
    return tuple(targets)


def _side(direction: Any) -> str:
    """版本方向 → 腿的方向；取值由 `rules.py` 校验，这里只把未知值判成装配错误。"""

    if not isinstance(direction, str) or direction not in _SIDES:
        raise ValidationError(f"规则里的方向不可用于回测: {direction!r}; 支持: {', '.join(_SIDES)}")
    return _SIDES[direction]


def _weight(sizing: Any) -> Decimal:
    """仓位规则里的腿权重；未配置时满仓。取值范围由 `rules.py` 校验。"""

    if not isinstance(sizing, Mapping) or "weight" not in sizing:
        return DEFAULT_WEIGHT
    return Decimal(str(sizing["weight"]))
