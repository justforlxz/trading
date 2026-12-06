"""把落库的 agent 决策转成回测的目标组合与止盈止损。

## 时序

决策在那根 K 线收盘后作出，因此它的效果落在**下一根**。两种输入按同一条口径对齐：

- 目标组合按决策那根的时刻给（`as_of` 等于该根 `open_time`），引擎既有的「上一根的
  目标在下一根成交」就是这条口径，本模块不再提前一根；
- 止盈止损按**生效时刻**给：决策那根的价位落在下一根上。价位若挂回决策自己那根，
  判定就会用同根 K 线的高低价——那正是模型作出决策时已经看到的高低，属于前视。

## 决策 → 目标组合

| 决策 | 目标组合 |
| --- | --- |
| `buy` / `sell` 且权重大于 0 | 一条多头 / 空头腿，权重取 `min(决策权重, 权重上限)` |
| `buy` / `sell` 且权重为 0 | 空腿组合（显式平掉，与 `advance_position` 的「权重 0 即空仓」一致） |
| `hold` | 不给目标组合：引擎在该根不调仓，等于维持既有持仓 |
| `response_status != ok` | 同 `hold`，并计入缺失根数 |

`hold` 不给目标组合，而不是给一条权重 0 的腿：`TargetPortfolio` 的空腿表示「不持有」，
给权重 0 的腿等于每根都清仓。而 `hold` 的契约是「什么都不改」（见
`app.agent.position.advance_position`），决策行上的 `weight` 只是模型对当前仓位的描述。
落库数据也是这样：`hold` 行带权重与价位，说明它在维持仓位而不是在清仓。

## 方向

腿的方向由决策动作决定（`buy` → 多头、`sell` → 空头），策略版本声明的 `direction` 由
调用方在 `_targets` 里过滤。方向与版本不符的决策只丢掉那条腿，它的价位也不进入
`exits`：价位是按决策方向算的，套到反向持仓上会把止损当止盈用。

## 价位怎么沿用

- `buy` / `sell` 给的是这条腿完整的价位：两项都留空即不设价位，也不再沿用旧的。
- `hold` 与缺失决策不动仓位，价位沿用上一份；`hold` 自己给了价位就换成新的。
- 空仓（权重 0）之后不再挂价位。

## 缺失

区间内没有 `ok` 决策的每一根都算一根缺失（未生成与生成失败同样按 `hold` 处理）。
缺失根数随运行记录落库，读结果时能看到「缺失 N 根」，不会被当成一份完整决策。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from app.agent import DecisionRecord, list_decisions
from app.backtest.costs import decimal_text
from app.backtest.simulation import LegExit
from app.core import ValidationError
from app.strategy import TargetLeg, TargetPortfolio, side_allowed

__all__ = ["AgentRunInputs", "agent_run_inputs", "decisions_fingerprint"]

ZERO = Decimal(0)

#: 决策动作 → 腿方向；`hold` 不在表里，它不改仓位。
_SIDES: dict[str, str] = {"buy": "long", "sell": "short"}

#: 版本参数里 agent 回测要读的那三项的键名。
_MODEL_KEY = "model"
_RUN_KEY = "run_key"
_MAX_WEIGHT_KEY = "max_weight"


@dataclass(frozen=True, slots=True)
class AgentRunInputs:
    """一次 agent 回测的引擎输入，以及它来自哪一份决策。

    `exits` 按生效时刻索引：每个 bar 一条，那根不设价位就是空映射。`missing_bars` 是
    区间内没有 `ok` 决策的根数；`fingerprint` 是这份决策集的内容摘要，进 `result_hash`，
    因此换一份决策重跑不会命中上一次运行的判重。
    """

    targets: tuple[TargetPortfolio, ...]
    exits: Mapping[datetime, Mapping[str, LegExit]]
    missing_bars: int
    fingerprint: str


def agent_run_inputs(
    *,
    inst_id: str,
    product_key: str,
    bar: str,
    direction: str,
    parameters: Mapping[str, Any],
    timeline: Sequence[datetime],
    weight_cap: Decimal,
) -> AgentRunInputs:
    """按版本参数读决策，产出这次回测的目标组合、逐 bar 价位与缺失根数。

    `timeline` 是本次回测的已收盘 K 线时刻（严格递增）；决策只在这些时刻上成交，其余
    时点的行（例如落在非交易日）不参与。`weight_cap` 是请求给的权重上限，与参数里的
    权重上限取小——策略说最多能拿多少、用户说最多能拿多少，两者取更紧的那个。
    `direction` 是策略版本声明的方向：与它不符的决策不更新价位，腿本身由 `_targets` 丢掉。
    """

    if not timeline:
        raise ValidationError("agent 回测的行情时间轴不能为空")
    cap = weight_cap
    declared_cap = _declared_weight(parameters)
    if declared_cap is not None:
        cap = min(cap, declared_cap)

    decisions = list_decisions(
        inst_id=inst_id,
        bar=bar,
        start=timeline[0],
        end=timeline[-1],
        model=_declared_text(parameters, _MODEL_KEY),
        run_key=_declared_text(parameters, _RUN_KEY),
    )
    known = set(timeline)
    cases = [decision for decision in decisions if decision.as_of in known]
    if not cases:
        raise ValidationError(
            f"标的 {inst_id} 在 {timeline[0].isoformat()} 到 {timeline[-1].isoformat()} "
            "没有可回放的 agent 决策"
        )
    targets, exits = _plan(
        cases, product_key=product_key, cap=cap, timeline=timeline, direction=direction
    )
    return AgentRunInputs(
        targets=targets,
        exits=exits,
        missing_bars=_missing_bars(timeline, cases),
        fingerprint=decisions_fingerprint(cases),
    )


def decisions_fingerprint(cases: Sequence[DecisionRecord]) -> str:
    """决策集的内容摘要：时点、动作、权重、价位与状态，按时间顺序取 sha256。

    `data_fingerprint` 回答「喂了哪一批 K 线」，这一份回答「用了哪一批决策」。同一段
    行情、同一套参数但换一组决策，结果必然不同，`result_hash` 必须跟着变，否则第二次
    提交会被当成「同配置重跑」直接复用上一次运行。
    """

    payload = [
        [
            decision.as_of.isoformat(),
            decision.action,
            decimal_text(decision.weight),
            None if decision.target_price is None else decimal_text(decision.target_price),
            None if decision.stop_price is None else decimal_text(decision.stop_price),
            decision.response_status,
        ]
        for decision in cases
    ]
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _plan(
    cases: Sequence[DecisionRecord],
    *,
    product_key: str,
    cap: Decimal,
    direction: str,
    timeline: Sequence[datetime],
) -> tuple[tuple[TargetPortfolio, ...], dict[datetime, Mapping[str, LegExit]]]:
    """逐根推进：目标组合按决策那根记，价位按下一根记，没有新决策的根沿用上一份。"""

    targets: list[TargetPortfolio] = []
    exits: dict[datetime, Mapping[str, LegExit]] = {}
    active: Mapping[str, LegExit] = {}
    pointer = 0
    for moment in timeline:
        # 本根生效的是「更早时刻」的决策：当根决策作出时这根已经收盘，无法再成交。
        while pointer < len(cases) and cases[pointer].as_of < moment:
            decision = cases[pointer]
            pointer += 1
            if decision.response_status != "ok":
                continue  # 缺失按 hold：仓位与价位都不动
            if decision.action in _SIDES:
                weight = min(decision.weight, cap)
                targets.append(
                    TargetPortfolio(
                        as_of=decision.as_of,
                        legs=()
                        if weight <= ZERO
                        else (
                            TargetLeg(
                                product_key=product_key,
                                side=_SIDES[decision.action],
                                target_weight=weight,
                                reason=f"agent {decision.action}",
                            ),
                        ),
                    )
                )
                if weight <= ZERO:
                    active = {}
                elif side_allowed(direction, _SIDES[decision.action]):
                    # 方向不符的决策只丢掉腿（由 `_targets` 做），它的价位也不能借给
                    # 仍然持有的同向腿——空头止损价在现价上方，会被当成多头止盈。
                    active = _levels(decision, product_key)
            elif decision.target_price is not None or decision.stop_price is not None:
                # hold 给了价位：仓位不动，把这条腿的止盈止损换成新的。
                active = _levels(decision, product_key)
        exits[moment] = active
    return tuple(targets), exits


def _levels(decision: DecisionRecord, product_key: str) -> Mapping[str, LegExit]:
    """这条决策的价位；两项都留空就是「不设价位」，返回空映射。"""

    if decision.target_price is None and decision.stop_price is None:
        return {}
    return {
        product_key: LegExit(
            product_key,
            stop_loss=decision.stop_price,
            take_profit=decision.target_price,
        )
    }


def _missing_bars(timeline: Sequence[datetime], cases: Sequence[DecisionRecord]) -> int:
    """区间内没有 `ok` 决策的根数：未生成与生成失败都算缺失。"""

    covered = {decision.as_of for decision in cases if decision.response_status == "ok"}
    return sum(1 for moment in timeline if moment not in covered)


def _declared_text(parameters: Mapping[str, Any], name: str) -> str | None:
    """版本参数里的一个字符串项；没写就是 `None`。"""

    value = parameters.get(name)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"agent 策略参数 {name} 必须是非空字符串, 实际 {value!r}")
    return value.strip()


def _declared_weight(parameters: Mapping[str, Any]) -> Decimal | None:
    """版本参数里的权重上限；没写就是 `None`，写了必须在 (0, 1] 内。"""

    value = parameters.get(_MAX_WEIGHT_KEY)
    if value is None:
        return None
    try:
        weight = Decimal(str(value))
    except (ArithmeticError, ValueError) as exc:
        raise ValidationError(
            f"agent 策略参数 {_MAX_WEIGHT_KEY} 必须是数值, 实际 {value!r}"
        ) from exc
    if not weight.is_finite() or not ZERO < weight <= Decimal(1):
        raise ValidationError(f"agent 策略参数 {_MAX_WEIGHT_KEY} 必须在 (0, 1] 内, 实际 {weight}")
    return weight
