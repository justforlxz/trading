"""条件规则 → 逐时点目标组合：进场/出场状态机、方向、权重与「不使用未来数据」。

求值是纯函数，用例只造 K 线、不碰数据库与网络。这里断言的是回测真正消费的那一层：
每个时点给不出腿、给哪条腿、权重多少。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.core import Bar, Timeframe, ValidationError
from app.strategy import condition_targets
from app.strategy.rules import normalize_rule

_START = datetime(2026, 1, 1, tzinfo=UTC)


def make_bars(closes: Sequence[int | float], *, bar: str = "1d") -> list[Bar]:
    """按收盘价造 K 线；高低价取收盘价上下各 1，成交量固定。"""

    timeframe = Timeframe.parse(bar)
    return [
        Bar(
            inst_id="BTC-USDT",
            timeframe=timeframe,
            open_time=_START + index * timedelta(seconds=timeframe.seconds),
            open=Decimal(str(close)),
            high=Decimal(str(close)) + 1,
            low=Decimal(str(close)) - 1,
            close=Decimal(str(close)),
            volume=Decimal(1000),
            confirm=True,
            source="test",
        )
        for index, close in enumerate(closes)
    ]


def close_vs(op: str, value: int | float) -> dict[str, Any]:
    return {
        "left": {"indicator": "close", "output": "close"},
        "op": op,
        "right": {"value": value},
    }


def rule(
    *,
    entry: dict[str, Any],
    exit_: dict[str, Any],
    direction: str = "long_only",
    weight: float | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "timeframe": "1d",
        "direction": direction,
        "entry": {"logic": "and", "conditions": [entry]},
        "exit": {"logic": "or", "conditions": [exit_]},
    }
    if weight is not None:
        payload["position_sizing"] = {"type": "equal_weight", "weight": weight}
    normalized, _ = normalize_rule(payload, timeframe="1d", direction=direction)
    return normalized


def legs_of(targets: Sequence[Any]) -> list[tuple[str, Decimal] | None]:
    """每个时点的腿（产品键 + 权重）；没有腿记 `None`。"""

    return [
        None if not target.legs else (target.legs[0].product_key, target.legs[0].target_weight)
        for target in targets
    ]


def test_entry_opens_and_exit_closes() -> None:
    """进场成立即持有，出场成立即清仓：中间没有新信号时保持上一次的状态。"""

    bars = make_bars([100, 102, 101, 99, 103])
    targets = condition_targets(
        rule(entry=close_vs("gt", 101), exit_=close_vs("lt", 101)),
        bars,
        product_key="BTC",
    )

    assert [target.as_of for target in targets] == [bar.open_time for bar in bars]
    assert legs_of(targets) == [
        None,
        ("BTC", Decimal(1)),
        ("BTC", Decimal(1)),
        None,
        ("BTC", Decimal(1)),
    ]


def test_exit_wins_when_both_conditions_hold_on_the_same_bar() -> None:
    """同一根上进场与出场同时成立时先离场，不留下「既进又出」的歧义。"""

    bars = make_bars([100, 101, 102])
    targets = condition_targets(
        rule(entry=close_vs("gt", 99), exit_=close_vs("gt", 99)),
        bars,
        product_key="BTC",
    )

    assert legs_of(targets) == [None, None, None]


def test_weight_comes_from_position_sizing() -> None:
    """配置了仓位规则就按它给权重；没配置时单腿满仓。"""

    bars = make_bars([100, 102, 103])
    configured = condition_targets(
        rule(entry=close_vs("gt", 101), exit_=close_vs("lt", 101), weight=0.3),
        bars,
        product_key="BTC",
    )
    default = condition_targets(
        rule(entry=close_vs("gt", 101), exit_=close_vs("lt", 101)),
        bars,
        product_key="BTC",
    )

    assert legs_of(configured) == [None, ("BTC", Decimal("0.3")), ("BTC", Decimal("0.3"))]
    assert legs_of(default) == [None, ("BTC", Decimal(1)), ("BTC", Decimal(1))]


@pytest.mark.parametrize(
    ("direction", "side"),
    [("long_only", "long"), ("short_only", "short"), ("long_short", "long")],
)
def test_side_follows_the_version_direction(direction: str, side: str) -> None:
    """方向由版本决定；`long_short` 本轮按做多处理（规则里没有做空的进场条件）。"""

    bars = make_bars([100, 102])
    targets = condition_targets(
        rule(entry=close_vs("gt", 101), exit_=close_vs("lt", 101), direction=direction),
        bars,
        product_key="BTC",
    )

    assert targets[1].legs[0].side == side


def test_no_look_ahead() -> None:
    """只喂到第 i 根时，前 i 根的目标组合与全量跑完全一致。"""

    bars = make_bars([100, 103, 101, 104, 99, 105, 98, 106])
    full = condition_targets(
        rule(entry=close_vs("cross_above", 102), exit_=close_vs("cross_below", 100)),
        bars,
        product_key="BTC",
    )

    for length in range(1, len(bars) + 1):
        prefix = condition_targets(
            rule(entry=close_vs("cross_above", 102), exit_=close_vs("cross_below", 100)),
            bars[:length],
            product_key="BTC",
        )
        assert prefix == full[:length], f"前 {length} 根与全量跑不一致"


def test_empty_bars_produce_no_targets() -> None:
    """没有 K 线就没有时点；空序列不是「一直持有」。"""

    targets = condition_targets(
        rule(entry=close_vs("gt", 0), exit_=close_vs("lt", 0)),
        [],
        product_key="BTC",
    )

    assert targets == ()


def test_unknown_direction_is_rejected() -> None:
    """方向不在规则允许的取值里时直接判错，不猜一个默认方向。"""

    bars = make_bars([100, 102])
    with pytest.raises(ValidationError, match="方向不可用于回测"):
        condition_targets(
            {
                "direction": "sideways",
                "entry": {"logic": "and", "conditions": [close_vs("gt", 0)]},
                "exit": {"logic": "or", "conditions": [close_vs("lt", 0)]},
            },
            bars,
            product_key="BTC",
        )
