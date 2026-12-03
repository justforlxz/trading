"""交易标的：统一模型、上游分类映射与同步。

门面即出口：跨包只允许 `from app.instrument import ...`。
"""

from app.instrument.model import Instrument, InstrumentPair, spot_currency
from app.instrument.rules import TradingRules, okx_source, trading_categories, trading_rules
from app.instrument.service import (
    DEFAULT_QUOTE_CURRENCY,
    SyncReport,
    TradableRef,
    display_symbol,
    get_instrument,
    get_instrument_pair,
    get_instruments,
    list_instruments,
    list_tradable,
    list_tradable_refs,
    resolve_instrument,
    sync_instruments,
)
from app.instrument.valuation import CostLeg, base_quantity, notional_value, weighted_cost

__all__ = [
    "DEFAULT_QUOTE_CURRENCY",
    "CostLeg",
    "Instrument",
    "InstrumentPair",
    "SyncReport",
    "TradableRef",
    "TradingRules",
    "base_quantity",
    "display_symbol",
    "get_instrument",
    "get_instrument_pair",
    "get_instruments",
    "list_instruments",
    "list_tradable",
    "list_tradable_refs",
    "notional_value",
    "okx_source",
    "resolve_instrument",
    "spot_currency",
    "sync_instruments",
    "trading_categories",
    "trading_rules",
    "weighted_cost",
]
