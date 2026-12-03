"""按数量单位换算持仓名义价值与合并成本价。

交易所永续的数量单位是合约张数，现货与手动持仓的数量单位是基础币数量。两类数量
不能直接相乘，必须由标的类别给出单位，再按合约面值与乘数换算。这里只做纯计算，
不读库、不联网；缺价格或合约规格时返回 `None`，不用 0 冒充。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from app.core import ValidationError

__all__ = [
    "QTY_UNIT_BASE",
    "QTY_UNIT_CONTRACT",
    "CostLeg",
    "base_quantity",
    "notional_value",
    "weighted_cost",
]

QTY_UNIT_BASE = "base"
QTY_UNIT_CONTRACT = "contract"

_ZERO = Decimal(0)


def notional_value(
    *,
    size: Decimal,
    price: Decimal | None,
    qty_unit: str,
    ct_val: Decimal | None = None,
    ct_mult: Decimal | None = None,
) -> Decimal | None:
    """按数量单位换算名义价值；缺价格或合约规格时返回 `None`。"""

    if price is None:
        return None
    quantity = base_quantity(size=size, qty_unit=qty_unit, ct_val=ct_val, ct_mult=ct_mult)
    if quantity is None:
        return None
    return quantity * price


def base_quantity(
    *,
    size: Decimal,
    qty_unit: str,
    ct_val: Decimal | None = None,
    ct_mult: Decimal | None = None,
) -> Decimal | None:
    """一个持仓折成基础币数量；合约缺面值或乘数时返回 `None`。

    数量不分方向：空头与多头持有的是同一个标的的同一份敞口，合并成本时按数量加权。
    """

    if qty_unit == QTY_UNIT_BASE:
        return abs(size)
    if qty_unit == QTY_UNIT_CONTRACT:
        if ct_val is None or ct_mult is None:
            return None
        return abs(size) * ct_val * ct_mult
    raise ValidationError(f"未知数量单位 {qty_unit!r}")


@dataclass(frozen=True, slots=True)
class CostLeg:
    """一条持仓的成本腿：数量、成本价与它自己的数量单位。

    现货、永续与手动持仓的成本价来自不同字段，单位也不同，因此由调用方折算好单位
    再一起传进来，这里不判断业务来源。
    """

    size: Decimal
    avg_px: Decimal
    qty_unit: str = QTY_UNIT_BASE
    ct_val: Decimal | None = None
    ct_mult: Decimal | None = None


def weighted_cost(legs: Sequence[CostLeg]) -> Decimal | None:
    """多条持仓合并后的加权成本价；任何一条算不出成本就整体未知。

    权重是基础币数量，不是名义价值：名义价值随最新价变化，用它加权会让成本线跟着
    行情漂移，同一个仓位的「成本」每秒都不一样。

    有一条腿的成本价或数量单位不全时返回 `None` 而不是拿已知的几条凑一个数——一部分
    未知的平均值看起来像确数，会把成本线画到错误的价位上。
    """

    if not legs:
        return None
    cost_total = _ZERO
    quantity_total = _ZERO
    for leg in legs:
        if leg.avg_px <= _ZERO:
            return None
        quantity = base_quantity(
            size=leg.size, qty_unit=leg.qty_unit, ct_val=leg.ct_val, ct_mult=leg.ct_mult
        )
        if quantity is None:
            return None
        cost_total += leg.avg_px * quantity
        quantity_total += quantity
    if quantity_total == _ZERO:
        return None
    return cost_total / quantity_total
