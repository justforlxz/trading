"""标的数量换算与合并成本价：已知答案用例。

现货按基础币数量记账，永续按合约张数记账，两者要先折成同一个单位才能相加。图表上的
成本线就是「现货与永续合并后的一条加权成本」，权重是基础币数量，不是名义价值：名义
价值随最新价漂移，用它加权会让同一条持仓的成本价每秒都在变。
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.core import ValidationError
from app.instrument import CostLeg, base_quantity, weighted_cost


def test_base_quantity_multiplies_contract_size_by_the_contract_spec() -> None:
    """永续的张数要乘合约面值与乘数，现货的数量本身就是基础币数量。"""

    assert base_quantity(size=Decimal("2"), qty_unit="base") == Decimal("2")
    assert base_quantity(
        size=Decimal("2"),
        qty_unit="contract",
        ct_val=Decimal("0.1"),
        ct_mult=Decimal("10"),
    ) == Decimal("2")


def test_base_quantity_is_direction_free() -> None:
    """空头与多头持有的是同一份敞口，数量取绝对值。"""

    assert base_quantity(size=Decimal("-3"), qty_unit="base") == Decimal("3")


def test_base_quantity_needs_the_contract_spec() -> None:
    """缺合约面值或乘数时算不出来，返回 `None` 而不是按张数当币数。"""

    assert base_quantity(size=Decimal("2"), qty_unit="contract") is None


def test_unknown_quantity_unit_is_an_error() -> None:
    """未登记的数量单位是代码错误，不静默按基础币处理。"""

    with pytest.raises(ValidationError):
        base_quantity(size=Decimal("1"), qty_unit="share")


def test_weighted_cost_mixes_spot_and_contracts_by_base_quantity() -> None:
    """2 股现货成本 300 + 2 张合约（各 1 股）成本 226.8，合并后 4 股、均价 263.4。"""

    cost = weighted_cost(
        [
            CostLeg(size=Decimal("2"), avg_px=Decimal("300")),
            CostLeg(
                size=Decimal("2"),
                avg_px=Decimal("226.8"),
                qty_unit="contract",
                ct_val=Decimal("1"),
                ct_mult=Decimal("1"),
            ),
        ]
    )

    assert cost == Decimal("263.4")


def test_weighted_cost_of_one_leg_is_that_cost() -> None:
    assert weighted_cost([CostLeg(size=Decimal("2"), avg_px=Decimal("300"))]) == Decimal("300")


def test_weighted_cost_without_positions_is_unknown() -> None:
    """没有持仓时没有成本价，返回 `None`，不由调用方补 0。"""

    assert weighted_cost([]) is None


def test_weighted_cost_is_unknown_when_any_leg_has_no_cost() -> None:
    """有一条腿没有成本价时整体未知：只拿已知的几条算出的均价会画到错误的价位。"""

    assert (
        weighted_cost(
            [
                CostLeg(size=Decimal("2"), avg_px=Decimal("300")),
                CostLeg(size=Decimal("1"), avg_px=Decimal("0")),
            ]
        )
        is None
    )


def test_weighted_cost_is_unknown_when_a_leg_has_no_quantity() -> None:
    """合约缺面值时折不出数量，整体未知。"""

    assert (
        weighted_cost(
            [
                CostLeg(size=Decimal("2"), avg_px=Decimal("300")),
                CostLeg(size=Decimal("1"), avg_px=Decimal("226.8"), qty_unit="contract"),
            ]
        )
        is None
    )
