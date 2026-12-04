"""自选与标的详情契约：行情快照、K 线与相关标的。

所有响应模型带 `examples`，它们随 `contracts/openapi.json` 一起成为前端 MSW
fixture 的唯一来源；页面不得另造数据。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api.schemas.analysis import AnalysisBar
from app.api.schemas.common import (
    AssetType,
    Bar,
    Candle,
    DataSource,
    DecimalString,
    ExecutionMode,
    InstrumentInfo,
    InstrumentRef,
    SiblingQuote,
    Signal,
    StrategyStatus,
    UtcDatetime,
)

__all__ = [
    "CandleSeriesResponse",
    "InstrumentDetailResponse",
    "InstrumentListResponse",
    "InstrumentSearchResponse",
    "InstrumentSyncRequest",
    "InstrumentSyncResponse",
    "RelatedInstrument",
    "RelatedInstrumentsResponse",
    "WatchlistAddRequest",
    "WatchlistItem",
    "WatchlistResponse",
    "WatchlistStrategy",
    "WatchlistUpdateRequest",
]

_EXAMPLE_INSTRUMENT = {
    "inst_id": "XAAPL-USDT",
    "inst_type": "SPOT",
    "product_key": "AAPL",
    "asset_type": "tokenized_equity",
    "base_currency": "XAAPL",
    "quote_currency": "USDT",
    "tick_size": "0.01",
    "lot_size": "0.001",
    "min_order_size": "0.001",
    "listing_time": "2026-07-01T00:00:00Z",
    "trading_status": "live",
    "max_leverage": None,
}

_EXAMPLE_SIGNAL = {
    "signal_id": "sig_0001",
    "strategy_instance_id": "si_0001",
    "inst_id": "XAAPL-USDT",
    "inst_type": "SPOT",
    "action": "BUY",
    "bar": "1h",
    "price": "231.42",
    "reason": "MA20 上穿 MA60",
    "generated_at": "2026-11-10T07:00:00Z",
    "target_weight": "0.25",
}


_EXAMPLE_ITEM = {
    "instrument": _EXAMPLE_INSTRUMENT,
    "group": "美股",
    "last_price": "231.42",
    "change_pct_24h": "1.86",
    "volume_24h_quote": "4821334.55",
    "trend": "bullish",
    "rsi_14": "61.4",
    "atr_pct_14": "2.3",
    "candle_count": 846,
    "last_candle_at": "2026-11-12T16:00:00Z",
    "data_status": "ok",
    "strategy": {
        "instance_id": "si_0001",
        "name": "AAPL 趋势",
        "status": "live_running",
        "execution_mode": "paper",
        "enabled": True,
    },
    "last_signal": _EXAMPLE_SIGNAL,
}


#: 市场趋势三态。取值顺序与 `AdviceSentiment`（`app.api.schemas.agent`）保持一致：
#: 两个 Literal 的值集合相同，顺序不同会让「谁先生成」决定 OpenAPI 里的枚举排列，
#: 换一个 pydantic 版本就换一份 `contracts/openapi.json`。
TrendStatus = Literal["bullish", "neutral", "bearish"]
DataStatus = Literal["ok", "partial", "missing"]


class WatchlistStrategy(BaseModel):
    """自选行关联的运行策略；一个标的可能被多个实例引用，这里只显示最近建立的一个。"""

    instance_id: str
    name: str
    status: StrategyStatus
    execution_mode: ExecutionMode
    enabled: bool


class WatchlistItem(BaseModel):
    """自选列表一行：日线快照、技术指标、数据覆盖与关联运行态。

    价格与派生指标都可能为 `null`：该行没有日线时如实留空，不补 0。
    `data_status` 区分「没有 K 线」与「有 K 线但指标历史不足」。
    """

    instrument: InstrumentInfo
    group: str
    last_price: DecimalString | None
    change_pct_24h: DecimalString | None
    volume_24h_quote: DecimalString | None
    trend: TrendStatus | None
    rsi_14: DecimalString | None
    atr_pct_14: DecimalString | None
    candle_count: int
    last_candle_at: UtcDatetime | None
    data_status: DataStatus
    strategy: WatchlistStrategy | None = None
    last_signal: Signal | None = None
    model_config = ConfigDict(json_schema_extra={"examples": [_EXAMPLE_ITEM]})


class WatchlistResponse(BaseModel):
    items: list[WatchlistItem]
    groups: list[str]

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"items": [_EXAMPLE_ITEM], "groups": ["美股", "加密"]}]}
    )


class WatchlistAddRequest(BaseModel):
    inst_id: str
    group: str = "默认"


class WatchlistUpdateRequest(BaseModel):
    group: str


class InstrumentSearchResponse(BaseModel):
    items: list[InstrumentRef]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "items": [
                        {
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "product_key": "AAPL",
                            "asset_type": "tokenized_equity",
                            "base_currency": "XAAPL",
                            "quote_currency": "USDT",
                        },
                        {
                            "inst_id": "AAPL-USDT-SWAP",
                            "inst_type": "SWAP",
                            "product_key": "AAPL",
                            "asset_type": "tokenized_equity",
                            "base_currency": "AAPL",
                            "quote_currency": "USDT",
                        },
                    ]
                }
            ]
        }
    )


class InstrumentListResponse(BaseModel):
    """某一类别的可交易标的（`state == live`）；交易参数走详情端点。"""

    items: list[InstrumentRef]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "items": [
                        {
                            "inst_id": "AAPL-USDT-SWAP",
                            "inst_type": "SWAP",
                            "product_key": "AAPL",
                            "asset_type": "tokenized_equity",
                            "base_currency": "AAPL",
                            "quote_currency": "USDT",
                        }
                    ]
                }
            ]
        }
    )


class InstrumentSyncRequest(BaseModel):
    """单标的按需同步：周期限定详情页支持的三种，天数留给调用方覆盖默认窗口。"""

    bar: AnalysisBar = "1d"
    days: int | None = Field(default=None, ge=1, le=3650)


class InstrumentSyncResponse(BaseModel):
    """同步只被接受，不在请求内等待；真正的结果写在 `data_sync_jobs`。"""

    inst_id: str
    bar: AnalysisBar
    days: int
    status: Literal["started", "already_running", "fresh", "backoff"]
    requested_at: UtcDatetime

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "inst_id": "XAAPL-USDT",
                    "bar": "1d",
                    "days": 400,
                    "status": "started",
                    "requested_at": "2026-11-16T08:00:00Z",
                }
            ]
        }
    )


class InstrumentDetailResponse(BaseModel):
    instrument: InstrumentInfo
    siblings: list[SiblingQuote]
    latest_signal: Signal | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "instrument": _EXAMPLE_INSTRUMENT,
                    "siblings": [
                        {
                            "inst_id": "AAPL-USDT-SWAP",
                            "inst_type": "SWAP",
                            "last_price": "231.55",
                            "price_spread_pct": "0.06",
                        }
                    ],
                    "latest_signal": _EXAMPLE_SIGNAL,
                }
            ]
        }
    )


class CandleSeriesResponse(BaseModel):
    """K 线窗口。数据不足时 `available_from` 如实反映真实起点，禁止补造。"""

    inst_id: str
    bar: Bar
    data_source: DataSource
    available_from: UtcDatetime | None = None
    available_to: UtcDatetime | None = None
    has_gap: bool = False
    candles: list[Candle]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "inst_id": "XAAPL-USDT",
                    "bar": "1h",
                    "data_source": "okx",
                    "available_from": "2026-11-10T05:00:00Z",
                    "available_to": "2026-11-10T07:00:00Z",
                    "has_gap": False,
                    "candles": [
                        {
                            "open_time": "2026-11-10T07:00:00Z",
                            "open": "229.80",
                            "high": "232.10",
                            "low": "229.44",
                            "close": "231.42",
                            "volume": "1520.335",
                            "is_closed": True,
                            "data_source": "okx",
                        }
                    ],
                }
            ]
        }
    )


class RelatedInstrument(BaseModel):
    inst_id: str
    product_key: str
    asset_type: AssetType
    correlation: DecimalString
    window_days: int


class RelatedInstrumentsResponse(BaseModel):
    inst_id: str
    window_days: int
    items: list[RelatedInstrument]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "inst_id": "XAAPL-USDT",
                    "window_days": 30,
                    "items": [
                        {
                            "inst_id": "XQQQ-USDT",
                            "product_key": "QQQ",
                            "asset_type": "tokenized_equity",
                            "correlation": "0.87",
                            "window_days": 30,
                        }
                    ],
                }
            ]
        }
    )
