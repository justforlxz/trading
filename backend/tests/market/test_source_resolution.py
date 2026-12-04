"""行情来源解析：唯一实现 `resolve_candle_source` 的三级选择。

详情页聚合与提示词预览共用这个函数：优先级一旦分叉，两边就会对同一标的、同一时刻
读出不同的行情表与指标。这里把「本类别来源优先 / 存量 `okx` 兜底 / 都没落过时仍返回
本类别来源」三种情形钉住。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.core import Bar, Timeframe
from app.instrument import Instrument, get_instrument, sync_instruments
from app.market import resolve_candle_source, upsert_candles
from tests.factories.instruments import make_ref, make_swap_ref

START = datetime(2026, 11, 1, 16, 0, tzinfo=UTC)
DAY = timedelta(days=1)


def _bars(inst_id: str, source: str, count: int = 3) -> list[Bar]:
    return [
        Bar(
            inst_id=inst_id,
            timeframe=Timeframe.parse("1d"),
            open_time=START + DAY * index,
            open=Decimal(100 + index),
            high=Decimal(101 + index),
            low=Decimal(99 + index),
            close=Decimal(100 + index),
            volume=Decimal(10),
            confirm=True,
            source=source,
        )
        for index in range(count)
    ]


def _instrument(inst_id: str) -> Instrument:
    row = get_instrument(inst_id)
    assert row is not None
    return row


def test_prefers_the_category_source_over_the_legacy_value() -> None:
    """两种来源并存时读本类别的那个，不读早期未区分形态的 `okx`。"""

    sync_instruments([make_swap_ref()])
    upsert_candles(_bars("AAPL-USDT-SWAP", "okx"))
    upsert_candles(_bars("AAPL-USDT-SWAP", "okx_swap"))

    assert resolve_candle_source(_instrument("AAPL-USDT-SWAP"), "1d") == "okx_swap"


def test_falls_back_to_the_legacy_okx_value() -> None:
    """只落过存量 `okx` 时读它，不因为本类别来源缺失就读出空序列。"""

    sync_instruments([make_ref()])
    upsert_candles(_bars("XAAPL-USDT", "okx"))

    assert resolve_candle_source(_instrument("XAAPL-USDT"), "1d") == "okx"


def test_returns_the_category_source_when_nothing_is_stored() -> None:
    """一条都没落过时仍返回本类别来源：读出来为空，由调用方按「没有行情」处理。"""

    sync_instruments([make_ref(), make_swap_ref()])

    assert resolve_candle_source(_instrument("XAAPL-USDT"), "1d") == "okx_spot"
    assert resolve_candle_source(_instrument("AAPL-USDT-SWAP"), "1d") == "okx_swap"


def test_never_borrows_the_other_shape_source() -> None:
    """现货标的只有永续来源的行情时，不借 `okx_swap` 的时间轴。"""

    sync_instruments([make_ref()])
    upsert_candles(_bars("XAAPL-USDT", "okx_swap"))

    assert resolve_candle_source(_instrument("XAAPL-USDT"), "1d") == "okx_spot"
