"""K 线回填：缺口计算、只补缺口、上限拒绝与进度。

拓扑与 `test_sync.py` 相同：真实 `OkxMarketData` → 线程内假 OKX → 测试库。
期望值由「窗口 + 周期」反推，不写死上游会返回几行。

窗口刻意选 365 天的整段时间：24/7 资产的日线在每个 UTC+8 零点一根，365 天正好
365 根——这样「回填后根数与交易日数一致」可以直接断言，不必猜边界。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import delete

from app.core import Bar, MarketDataPort, Timeframe, ValidationError
from app.db import session_scope
from app.instrument import Instrument, list_instruments, sync_instruments
from app.market import (
    Candle,
    describe_insufficient,
    load_candles,
    plan_backfill,
    run_backfill,
    to_epoch,
    upsert_candles,
)
from tests.factories.instruments import make_ref, make_swap_ref

#: 整段都在过去的 365 天：全部日线都已收盘，期望根数与实际根数可以直接对。
START = datetime(2025, 11, 1, tzinfo=UTC)
END = datetime(2026, 11, 1, tzinfo=UTC)
#: 365 天、24/7 资产的日线根数：`[START, END)` 里每个 UTC+8 零点一根。
EXPECTED_DAILY_BARS = 365
#: 单笔回填的根数上限（issue 契约定的 20000）：一年 1m 是 52.56 万根，远超它。
BACKFILL_CAP_BARS = 20_000
SPOT_SOURCE = "okx_spot"
SWAP_SOURCE = "okx_swap"
FIRST_DAILY_BAR = datetime(2025, 11, 1, 16, 0, tzinfo=UTC)


class FixedClock:
    """把「现在」钉在一个时刻：回填要知道哪些格子已经收盘。"""

    def __init__(self, at: datetime) -> None:
        self._at = at

    def now(self) -> datetime:
        return self._at


class CountingPort:
    """记录「打了几次 history-candles」的端口包装。

    只包一层，不复制适配器逻辑：断言的是「有没有访问上游」，不是上游返回了什么。
    """

    def __init__(self, inner: MarketDataPort) -> None:
        self._inner = inner
        self.history_calls = 0

    def history_candles(
        self,
        inst_id: str,
        timeframe: Timeframe,
        *,
        inst_type: str,
        after: datetime | None = None,
        limit: int = 100,
    ) -> list[Bar]:
        self.history_calls += 1
        return self._inner.history_candles(
            inst_id, timeframe, inst_type=inst_type, after=after, limit=limit
        )

    def close(self) -> None:
        self._inner.close()


@pytest.fixture()
def counting_port(market_port: MarketDataPort) -> Iterator[CountingPort]:
    port = CountingPort(market_port)
    yield port


def instrument(inst_id: str) -> Instrument:
    """从标的表取一行；写入走同步路径，形状与生产一致。"""

    return {row.symbol: row for row in list_instruments()}[inst_id]


def seed_instruments(*inst_ids: str) -> None:
    """按标的名写入标的行：带 `-SWAP` 后缀的按永续，其余按代币化股票现货。"""

    refs = [
        make_swap_ref(inst_id=inst_id) if inst_id.endswith("-SWAP") else make_ref(inst_id=inst_id)
        for inst_id in inst_ids
    ]
    sync_instruments(refs)


def test_plan_reports_the_whole_window_when_the_cache_is_empty(
    counting_port: CountingPort,
) -> None:
    """库里一根都没有时：整段都是缺口，请求次数按每页 100 根折算。"""

    seed_instruments("XAAPL-USDT")
    plan = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)

    item = plan.items[0]
    assert item.inst_id == "XAAPL-USDT"
    assert item.expected_bars == EXPECTED_DAILY_BARS
    assert item.cached_bars == 0
    assert item.bars_needed == EXPECTED_DAILY_BARS
    assert item.requests == 4  # ceil(365 / 100)
    assert [window.start for window in item.missing] == [FIRST_DAILY_BAR]
    assert [window.end for window in item.missing] == [END]
    assert item.earliest_available is None
    assert plan.needs_work
    assert counting_port.history_calls == 0, "算计划不应该访问上游"


def test_backfill_writes_every_expected_bar_and_a_second_plan_asks_for_nothing(
    counting_port: CountingPort,
) -> None:
    """回填把每一格都写进去；再算一次计划是 0 根 0 次请求（不重复打上游）。"""

    seed_instruments("XAAPL-USDT")
    plan = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)
    result = run_backfill(plan, counting_port)

    assert result.items[0].inserted == EXPECTED_DAILY_BARS
    assert result.items[0].pages == 4
    assert counting_port.history_calls == 4

    stored = load_candles("XAAPL-USDT", "1d", start=START, end=END, source=SPOT_SOURCE)
    assert len(stored) == EXPECTED_DAILY_BARS
    assert min(bar.open_time for bar in stored) == FIRST_DAILY_BAR

    again = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)
    assert again.bars_needed == 0
    assert again.requests == 0
    assert not again.needs_work
    calls_before = counting_port.history_calls
    run_backfill(again, counting_port)
    assert counting_port.history_calls == calls_before, "没有缺口时一次上游都不该打"


def test_plan_finds_a_middle_gap_even_when_both_ends_are_cached(
    counting_port: CountingPort,
) -> None:
    """首末都齐、中间停更三天：只补这三天，不重下整窗。"""

    seed_instruments("XAAPL-USDT")
    full = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)
    run_backfill(full, counting_port)
    full_prices = {
        bar.open_time: bar.close
        for bar in load_candles("XAAPL-USDT", "1d", start=START, end=END, source=SPOT_SOURCE)
    }

    gap_start = datetime(2026, 3, 2, 16, 0, tzinfo=UTC)
    gap_end = datetime(2026, 3, 5, 16, 0, tzinfo=UTC)
    with session_scope() as session:
        session.execute(
            delete(Candle).where(
                Candle.symbol == "XAAPL-USDT",
                Candle.bar == "1d",
                Candle.source == SPOT_SOURCE,
                Candle.open_time >= to_epoch(gap_start),
                Candle.open_time < to_epoch(gap_end),
            )
        )

    plan = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)
    item = plan.items[0]
    assert item.cached_bars == EXPECTED_DAILY_BARS - 3
    assert item.bars_needed == 3
    assert item.requests == 1
    assert [window.start for window in item.missing] == [gap_start]
    assert [window.end for window in item.missing] == [gap_end]
    assert item.earliest_available == FIRST_DAILY_BAR

    calls_before = counting_port.history_calls
    run_backfill(plan, counting_port)
    assert counting_port.history_calls == calls_before + 1, "只补缺口：一次请求就够"

    restored = {
        bar.open_time: bar.close
        for bar in load_candles("XAAPL-USDT", "1d", start=START, end=END, source=SPOT_SOURCE)
    }
    assert len(restored) == EXPECTED_DAILY_BARS
    assert restored == full_prices, "补回来的每一根都必须是同一份行情"


def test_cap_rejects_one_year_of_minute_bars(counting_port: CountingPort) -> None:
    """一年 1m 是 52.56 万根、约 5256 次请求：直接拒绝，并说清要多少、上限多少。"""

    seed_instruments("XAAPL-USDT")
    with pytest.raises(ValidationError) as raised:
        plan_backfill([instrument("XAAPL-USDT")], "1m", START, END, source=SPOT_SOURCE)

    message = str(raised.value)
    assert "525600" in message
    assert "5256" in message
    assert str(BACKFILL_CAP_BARS) in message
    assert "超过单次回填上限" in message
    assert counting_port.history_calls == 0, "超上限时一次上游都不该打"


def test_source_follows_the_instrument_class() -> None:
    """`okx` 按类别展开；显式给错类别（永续填 okx_spot）判错，不静默写错来源。"""

    seed_instruments("AAPL-USDT-SWAP")
    window_end = START + timedelta(days=2)
    plan = plan_backfill([instrument("AAPL-USDT-SWAP")], "1d", START, window_end, source="okx")
    assert plan.items[0].source == SWAP_SOURCE

    with pytest.raises(ValidationError) as raised:
        plan_backfill([instrument("AAPL-USDT-SWAP")], "1d", START, window_end, source=SPOT_SOURCE)
    assert "行情来源是 okx_swap" in str(raised.value)


def test_run_backfill_reports_cumulative_pages(counting_port: CountingPort) -> None:
    """进度按「已取回的页数」上报，跨标的连续累加，不按标的各自从 1 数。"""

    seed_instruments("XAAPL-USDT", "XMSFT-USDT")
    plan = plan_backfill(
        [instrument("XAAPL-USDT"), instrument("XMSFT-USDT")],
        "1d",
        START,
        END,
        source=SPOT_SOURCE,
    )
    events: list[tuple[str, int]] = []
    run_backfill(plan, counting_port, on_page=lambda owner, done: events.append((owner, done)))

    assert [done for _, done in events] == list(range(1, 9))
    assert {owner for owner, _ in events} == {"XAAPL-USDT", "XMSFT-USDT"}
    assert counting_port.history_calls == 8


def test_describe_insufficient_names_the_instrument_window_and_earliest_bar() -> None:
    """回测跑不动时的说明：哪个标的、缺多少根、库里最早一根是什么时候。"""

    seed_instruments("XAAPL-USDT")
    without = describe_insufficient(instrument("XAAPL-USDT"), "1d", START, END, source=SPOT_SOURCE)
    assert "XAAPL-USDT" in without
    assert "2025-11-01 ~ 2026-10-31" in without
    assert f"缺 {EXPECTED_DAILY_BARS} 根" in without
    assert "库里没有该标的的" in without
    assert "POST /api/backtests/candle-backfills" in without

    window_end = START + timedelta(days=2)
    upsert_candles(
        [
            Bar(
                inst_id="XAAPL-USDT",
                timeframe=Timeframe.parse("1d"),
                open_time=FIRST_DAILY_BAR,
                open=Decimal("10"),
                high=Decimal("10"),
                low=Decimal("10"),
                close=Decimal("10"),
                volume=Decimal("1"),
                confirm=True,
                source=SPOT_SOURCE,
            )
        ]
    )
    partial = describe_insufficient(
        instrument("XAAPL-USDT"), "1d", START, window_end, source=SPOT_SOURCE
    )
    assert "最新一根是 2025-11-01T16:00:00Z" in partial
    assert "缺 1 根" in partial


def test_plan_keeps_bars_needed_equal_to_the_sum_of_gap_lengths(
    counting_port: CountingPort,
) -> None:
    """`bars_needed` 与缺口各段根数之和一致：两种算法不能各说一套。"""

    seed_instruments("XAAPL-USDT")
    full = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)
    run_backfill(full, counting_port)
    replan = plan_backfill([instrument("XAAPL-USDT")], "1d", START, END, source=SPOT_SOURCE)

    item = replan.items[0]
    assert item.bars_needed == item.expected_bars - item.cached_bars
    assert item.bars_needed == sum(
        round((window.end - window.start) / timedelta(days=1)) for window in item.missing
    )


def test_unclosed_bar_is_not_counted_as_a_gap(counting_port: CountingPort) -> None:
    """窗口结束在「今天」时，还没收盘的那一根不算缺口。

    否则同一份请求永远差最后一格、每次都判定「有活要干」，把上游打成轮询。
    """

    seed_instruments("XAAPL-USDT")
    # 现在是 2026-11-29T07:30Z：11-28T16:00 开的那根要到 11-29T16:00 才收盘。
    clock = FixedClock(datetime(2026, 11, 29, 7, 30, tzinfo=UTC))
    start = datetime(2025, 11, 29, tzinfo=UTC)
    end = datetime(2026, 11, 29, tzinfo=UTC)

    plan = plan_backfill(
        [instrument("XAAPL-USDT")], "1d", start, end, source=SPOT_SOURCE, clock=clock
    )
    item = plan.items[0]
    assert item.expected_bars == EXPECTED_DAILY_BARS - 1, "最后一格还没收盘，不进期望"
    assert item.bars_needed == EXPECTED_DAILY_BARS - 1
    assert item.missing[-1].end == datetime(2026, 11, 28, 16, 0, tzinfo=UTC)

    run_backfill(plan, counting_port)
    replan = plan_backfill(
        [instrument("XAAPL-USDT")], "1d", start, end, source=SPOT_SOURCE, clock=clock
    )
    assert replan.bars_needed == 0
    assert not replan.needs_work, "补齐之后同一份请求必须收敛为「无事可做」"


def test_describe_insufficient_points_at_the_stored_source_for_the_legacy_value() -> None:
    """`okx` 是不区分形态的旧来源：说明必须指出该改成哪个来源，而不是让人去回填。

    回填只写 `okx_spot` / `okx_swap`，照「请先回填」做完同一个请求仍然失败；也不能
    一边说「缺 0 根、窗口内没有缺口」一边拒绝。
    """

    seed_instruments("XAAPL-USDT")
    detail = describe_insufficient(instrument("XAAPL-USDT"), "1d", START, END, source="okx")

    assert "旧来源" in detail
    assert "行情实际按 okx_spot 存放" in detail
    assert "请把数据源改成 okx_spot 后重试" in detail
    assert "缺 0 根" not in detail
    assert "candle-backfills" not in detail


def test_describe_insufficient_says_when_no_bar_has_closed_yet() -> None:
    """窗口里还没有已收盘的 K 线时直说，不能写成「缺 0 根，请先回填」。"""

    seed_instruments("XAAPL-USDT")
    clock = FixedClock(datetime(2026, 11, 29, 7, 30, tzinfo=UTC))
    detail = describe_insufficient(
        instrument("XAAPL-USDT"),
        "1d",
        datetime(2026, 11, 28, tzinfo=UTC),
        datetime(2026, 11, 29, tzinfo=UTC),
        source=SPOT_SOURCE,
        clock=clock,
    )

    assert "还没有已收盘的 K 线" in detail
    assert "缺 0 根" not in detail
    assert "candle-backfills" not in detail


def test_cap_is_checked_before_planning_the_remaining_instruments() -> None:
    """第一个标的超上限就停：不把后面标的的期望网格也枚举一遍。

    第二个标的的来源是故意给错的（现货行写成永续来源）。若先算完所有标的再判上限，
    报出来的是「行情来源是 okx_swap」；逐个判上限得到的才是上限拒绝。
    """

    seed_instruments("XAAPL-USDT", "AAPL-USDT-SWAP")
    with pytest.raises(ValidationError) as raised:
        plan_backfill(
            [instrument("XAAPL-USDT"), instrument("AAPL-USDT-SWAP")],
            "1m",
            START,
            END,
            source=SPOT_SOURCE,
        )

    assert "超过单次回填上限" in str(raised.value)
