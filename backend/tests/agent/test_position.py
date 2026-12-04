"""虚拟仓位推进：只累积决策，不撮合。

七个用例覆盖四条规则与两处容易写错的换算：方向翻转重置参考成本、同方向调权重不改成本、
权重归零回到空仓、空头浮盈亏取反、数量随名义权益折算。
"""

from __future__ import annotations

from decimal import Decimal

from app.agent import DEFAULT_EQUITY, VirtualPosition, advance_position


def test_default_equity_is_the_notional_baseline() -> None:
    """空仓默认按 10,000 的名义权益折算：生成阶段没有账户余额，这是唯一的基准。"""

    assert VirtualPosition().equity == DEFAULT_EQUITY
    assert VirtualPosition().side == "flat"


def test_hold_keeps_side_weight_and_cost() -> None:
    state = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.5"), close=Decimal("100")
    )
    moved = advance_position(state, action="hold", weight=Decimal(0), close=Decimal("110"))

    assert moved.side == "long"
    assert moved.weight == Decimal("0.5")
    assert moved.avg_cost == Decimal("100")
    # 持仓大小不随价格变化：数量沿用开仓时的 50，只有浮盈亏跟着新收盘价重估。
    assert moved.qty == state.qty == Decimal("50")
    assert moved.unrealized_pnl == Decimal("500")


def test_buy_opens_long_with_close_as_reference_cost() -> None:
    moved = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.4"), close=Decimal("200")
    )

    assert moved.side == "long"
    assert moved.weight == Decimal("0.4")
    assert moved.avg_cost == Decimal("200")
    assert moved.qty == Decimal("20")  # 0.4 × 10000 / 200
    assert moved.unrealized_pnl == Decimal("0")


def test_sell_opens_short_and_pnl_is_inverted() -> None:
    opened = advance_position(
        VirtualPosition(), action="sell", weight=Decimal("0.5"), close=Decimal("100")
    )
    cheaper = advance_position(opened, action="hold", weight=Decimal(0), close=Decimal("90"))

    assert opened.side == "short"
    assert opened.qty == Decimal("50")  # 0.5 × 10000 / 100
    # 空头在价格下跌时盈利：50 × (100 − 90) = 500。
    assert cheaper.unrealized_pnl == Decimal("500")


def test_long_pnl_tracks_price_move() -> None:
    opened = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.5"), close=Decimal("100")
    )
    richer = advance_position(opened, action="hold", weight=Decimal(0), close=Decimal("110"))

    assert richer.unrealized_pnl == Decimal("500")


def test_resizing_same_side_keeps_reference_cost() -> None:
    opened = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.5"), close=Decimal("100")
    )
    resized = advance_position(opened, action="buy", weight=Decimal("0.8"), close=Decimal("120"))

    assert resized.side == "long"
    assert resized.weight == Decimal("0.8")
    # 加权成本需要成交价与数量，那是撮合的结果；这里只保留最初的参考进场价。
    assert resized.avg_cost == Decimal("100")


def test_flipping_side_resets_reference_cost() -> None:
    long_state = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.5"), close=Decimal("100")
    )
    flipped = advance_position(
        long_state, action="sell", weight=Decimal("0.3"), close=Decimal("130")
    )

    assert flipped.side == "short"
    assert flipped.avg_cost == Decimal("130")
    assert flipped.unrealized_pnl == Decimal("0")


def test_zero_weight_flattens_the_position() -> None:
    long_state = advance_position(
        VirtualPosition(), action="buy", weight=Decimal("0.5"), close=Decimal("100")
    )
    flat = advance_position(long_state, action="buy", weight=Decimal(0), close=Decimal("100"))

    assert flat.side == "flat"
    assert flat.weight == Decimal(0)
    assert flat.qty == Decimal(0)
    assert flat.avg_cost is None
    assert flat.unrealized_pnl is None


def test_equity_scales_the_notional_quantity() -> None:
    state = VirtualPosition(equity=Decimal("50000"))
    moved = advance_position(state, action="buy", weight=Decimal("0.2"), close=Decimal("50"))

    assert moved.qty == Decimal("200")  # 0.2 × 50000 / 50
