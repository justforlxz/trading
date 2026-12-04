"""API 边界上的形状转换：持久化实体 → 契约模型。

只在 `app/api` 内复用；业务模块不感知 HTTP 契约，也不依赖这些模型。
"""

from __future__ import annotations

from decimal import Decimal, getcontext, localcontext

from app.api.schemas.common import InstrumentInfo, InstrumentRef
from app.instrument import Instrument

__all__ = ["decimal_str", "instrument_info", "instrument_ref", "optional_decimal_str"]

#: 契约 `DecimalString` 允许的最多小数位数。
_DECIMAL_PLACES = Decimal("1e-12")


def decimal_str(value: Decimal) -> str:
    """`Decimal` → 定点字符串：不带指数，最多 12 位小数，符合契约的 Decimal 形状。

    成交价与盈亏由价格、数量、费率连乘得到，有效数字可能超过契约允许的 12 位小数。
    这里按 12 位就近舍入；量化所需的上下文精度按整数位放宽，避免很大的数值
    （例如短样本年化收益）在默认精度下抛 `InvalidOperation`。
    """

    needed = value.adjusted() + 1 + abs(_DECIMAL_PLACES.as_tuple().exponent) + 2
    with localcontext() as context:
        context.prec = max(getcontext().prec, needed)
        quantized = value.quantize(_DECIMAL_PLACES)
    return format(quantized.normalize(), "f")


def instrument_ref(row: Instrument) -> InstrumentRef:
    """标的表实体的最小契约视图，用于搜索与列表。"""

    return InstrumentRef(
        inst_id=row.symbol,
        inst_type=row.inst_type,
        product_key=row.product_key,
        asset_type=row.asset_type,
        base_currency=row.base_currency,
        quote_currency=row.quote_currency,
    )


def instrument_info(row: Instrument) -> InstrumentInfo:
    """标的表实体的完整契约视图，带上自选与详情都需要的交易参数。"""

    return InstrumentInfo(
        inst_id=row.symbol,
        inst_type=row.inst_type,
        product_key=row.product_key,
        asset_type=row.asset_type,
        base_currency=row.base_currency,
        quote_currency=row.quote_currency,
        tick_size=optional_decimal_str(row.tick_size),
        lot_size=optional_decimal_str(row.lot_size),
        min_order_size=optional_decimal_str(row.min_order_size),
        listing_time=row.listing_time,
        trading_status=row.trading_status,
        max_leverage=optional_decimal_str(row.max_lever),
    )


def optional_decimal_str(value: Decimal | None) -> str | None:
    """可空 `Decimal` → 契约里的十进制字符串；`None` 原样保留（不写 `"0"`）。"""

    return None if value is None else decimal_str(value)
