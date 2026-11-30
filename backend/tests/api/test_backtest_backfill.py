"""K 线回填 API：计划、只补缺口、超上限拒绝与进度查询。

行情走真实适配器 → 线程内假 OKX，落库走真实写入路径，因此断言的根数都能从库里
再数一遍。回填队列注入「就地执行」的执行方：任务在同一条数据库连接上跑完，
断言不必等线程。
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core import Bar, MarketDataPort, Timeframe
from app.db import session_scope
from app.exchange import create_market_data
from app.instrument import sync_instruments
from app.jobs import BackfillQueue
from app.main import create_app
from app.market import Candle, to_epoch, upsert_candles
from tests.factories.instruments import make_ref, make_swap_ref

#: 三个现货标的：两个代币化股票加一个加密资产，覆盖「同一批里标的类别不同」。
SPOT_INSTRUMENTS = ("XAAPL-USDT", "XMSFT-USDT", "BTC-USDT")
#: 整段都在过去的一年：日线全部已收盘，因此「期望根数」不必排除还没收盘的那一根。
START_DATE = "2025-11-01"
END_DATE = "2026-10-31"
#: 24/7 资产的日线每天一根，这段区间含首含尾共 365 天。
EXPECTED_DAILY_BARS = 365
#: 每页 100 根：365 根要 4 次上游往返。
EXPECTED_PAGES_PER_INSTRUMENT = 4
FIRST_DAILY_BAR = datetime(2025, 11, 1, 16, tzinfo=UTC)
SPOT_SOURCE = "okx_spot"


class CountingPort:
    """包一层真实适配器，只数「打了几次 history-candles」。"""

    def __init__(self, inner: MarketDataPort, counter: list[int]) -> None:
        self._inner = inner
        self._counter = counter

    def history_candles(
        self,
        inst_id: str,
        timeframe: Timeframe,
        *,
        inst_type: str,
        after: datetime | None = None,
        limit: int = 100,
    ) -> list[Bar]:
        self._counter[0] += 1
        return self._inner.history_candles(
            inst_id, timeframe, inst_type=inst_type, after=after, limit=limit
        )

    def close(self) -> None:
        self._inner.close()


@pytest.fixture()
def history_calls() -> list[int]:
    return [0]


@pytest.fixture()
def backfill_client(fake_okx_settings, sync_scheduler, history_calls) -> Iterator[TestClient]:
    """注入就地执行的回填队列：任务在请求内跑完，结果落在同一条连接上。"""

    def factory() -> MarketDataPort:
        return CountingPort(create_market_data(settings=fake_okx_settings), history_calls)

    queue = BackfillQueue(port_factory=factory, runner=lambda task: task())
    with TestClient(create_app(on_demand_sync=sync_scheduler, backfill_queue=queue)) as client:
        sync_instruments([_spot_ref(inst_id) for inst_id in SPOT_INSTRUMENTS])
        yield client


def _spot_ref(inst_id: str):
    """现货标的快照：标的币种取标的名前半段，类别按币种前缀决定。

    代币化股票（`XAAPL`）的现货币种必须带 `X` 标记（`instCategory == 3`）；
    `BTC` 是加密资产（`instCategory == 1`），套用代币化股票的规则会被标的不合法跳过。
    """

    base = inst_id.split("-")[0]
    category = "3" if base.startswith("X") else "1"
    return make_ref(inst_id=inst_id, base_ccy=base, inst_category=category)


def backfill_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "instrument_ids": list(SPOT_INSTRUMENTS),
        "bar": "1d",
        "start_date": START_DATE,
        "end_date": END_DATE,
        "data_source": SPOT_SOURCE,
    }
    body.update(overrides)
    return body


def _request_window() -> tuple[datetime, datetime]:
    """请求区间的半开形式：起点零点、终点次日零点（结束日包含当天）。"""

    start = datetime.combine(datetime.fromisoformat(START_DATE).date(), time.min, tzinfo=UTC)
    end = datetime.combine(
        datetime.fromisoformat(END_DATE).date() + timedelta(days=1), time.min, tzinfo=UTC
    )
    return start, end


def stored_bars(inst_id: str, bar: str, source: str) -> int:
    """库里该标的该周期该来源在请求区间内的根数：用 SQL 数，不看接口自报。"""

    start, end = _request_window()
    with session_scope() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(Candle)
                .where(
                    Candle.symbol == inst_id,
                    Candle.bar == bar,
                    Candle.source == source,
                    Candle.open_time >= to_epoch(start),
                    Candle.open_time < to_epoch(end),
                )
            )
            or 0
        )


def test_backfill_reports_plan_progress_and_writes_every_expected_bar(
    backfill_client: TestClient, history_calls: list[int]
) -> None:
    """1 年 + 1d + 3 个标的：计划 1095 根 / 12 次请求，回填后库里正好 1095 根。"""

    created = backfill_client.post("/api/backtests/candle-backfills", json=backfill_body())
    assert created.status_code == 202, created.text
    body = created.json()

    assert body["status"] == "succeeded"
    plan = body["plan"]
    assert plan["bar"] == "1d"
    assert plan["data_source"] == SPOT_SOURCE
    assert plan["start_date"] == START_DATE
    assert plan["end_date"] == END_DATE
    assert plan["total_bars"] == len(SPOT_INSTRUMENTS) * EXPECTED_DAILY_BARS
    assert plan["total_requests"] == len(SPOT_INSTRUMENTS) * EXPECTED_PAGES_PER_INSTRUMENT
    for item in plan["items"]:
        assert item["inst_type"] == "SPOT"
        assert item["expected_bars"] == EXPECTED_DAILY_BARS
        assert item["cached_bars"] == 0
        assert item["bars_needed"] == EXPECTED_DAILY_BARS
        assert item["requests"] == EXPECTED_PAGES_PER_INSTRUMENT
        assert [window["start"] for window in item["missing"]] == ["2025-11-01T16:00:00Z"]
        assert item["earliest_available"] is None

    job = body["job"]
    assert job["status"] == "succeeded"
    assert job["total_bars"] == plan["total_bars"]
    assert job["done_requests"] == plan["total_requests"]
    assert {item["status"] for item in job["items"]} == {"succeeded"}
    assert history_calls[0] == plan["total_requests"]

    fetched = backfill_client.get(f"/api/backtests/candle-backfills/{job['job_id']}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json() == job

    for inst_id in SPOT_INSTRUMENTS:
        assert stored_bars(inst_id, "1d", SPOT_SOURCE) == EXPECTED_DAILY_BARS, inst_id


def test_repeating_the_same_backfill_request_touches_no_upstream(
    backfill_client: TestClient, history_calls: list[int]
) -> None:
    """第二次同样的请求是 `nothing_to_do`：0 根、0 次请求、0 次上游调用。"""

    first = backfill_client.post("/api/backtests/candle-backfills", json=backfill_body())
    assert first.status_code == 202, first.text
    calls_after_first = history_calls[0]

    second = backfill_client.post("/api/backtests/candle-backfills", json=backfill_body())
    assert second.status_code == 202, second.text
    body = second.json()

    assert body["status"] == "nothing_to_do"
    assert body["job"] is None
    assert body["plan"]["total_bars"] == 0
    assert body["plan"]["total_requests"] == 0
    cached = [item["cached_bars"] for item in body["plan"]["items"]]
    needed = [item["bars_needed"] for item in body["plan"]["items"]]
    assert cached == [EXPECTED_DAILY_BARS] * len(SPOT_INSTRUMENTS)
    assert needed == [0] * len(SPOT_INSTRUMENTS)
    assert history_calls[0] == calls_after_first


def test_one_year_of_minute_bars_is_rejected_before_any_upstream_call(
    backfill_client: TestClient, history_calls: list[int]
) -> None:
    """一年 1m 需要 52.56 万根、约 5256 次请求：400 说清数字，不超时、不返回空结果。"""

    created = backfill_client.post(
        "/api/backtests/candle-backfills",
        json=backfill_body(instrument_ids=["XAAPL-USDT"], bar="1m"),
    )
    assert created.status_code == 400, created.text
    detail = created.json()["detail"]
    assert "525600" in detail
    assert "5256" in detail
    assert "20000" in detail
    assert "超过单次回填上限" in detail
    assert history_calls[0] == 0, "超上限时一次上游都不该打"


def test_unknown_instrument_is_rejected(backfill_client: TestClient) -> None:
    created = backfill_client.post(
        "/api/backtests/candle-backfills",
        json=backfill_body(instrument_ids=["NOT-A-REAL-ID"]),
    )
    assert created.status_code == 400, created.text
    assert "未找到标的 NOT-A-REAL-ID" in created.json()["detail"]


def test_swap_source_mismatch_is_rejected(backfill_client: TestClient) -> None:
    """给永续标的填 `okx_spot` 会写出一份没人读的行情，因此直接判错。"""

    sync_instruments([make_swap_ref(inst_id="AAPL-USDT-SWAP")])
    created = backfill_client.post(
        "/api/backtests/candle-backfills",
        json=backfill_body(instrument_ids=["AAPL-USDT-SWAP"]),
    )
    assert created.status_code == 400, created.text
    assert "行情来源是 okx_swap" in created.json()["detail"]


def test_unknown_job_is_404(backfill_client: TestClient) -> None:
    fetched = backfill_client.get("/api/backtests/candle-backfills/cb_missing")
    assert fetched.status_code == 404
    assert "未找到 K 线回填任务 cb_missing" in fetched.json()["detail"]


def test_reversed_dates_are_400(backfill_client: TestClient) -> None:
    created = backfill_client.post(
        "/api/backtests/candle-backfills",
        json=backfill_body(start_date=END_DATE, end_date=START_DATE),
    )
    assert created.status_code == 400, created.text
    assert "晚于终点" in created.json()["detail"]


def test_plan_reports_cached_range_and_earliest_bar_for_a_partial_cache(
    backfill_client: TestClient,
) -> None:
    """已缓存一根时：计划只报剩下那些，并把「最早可用」如实写出来。"""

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

    created = backfill_client.post(
        "/api/backtests/candle-backfills",
        json=backfill_body(instrument_ids=["XAAPL-USDT"]),
    )
    assert created.status_code == 202, created.text
    item = created.json()["plan"]["items"][0]
    assert item["cached_bars"] == 1
    assert item["expected_bars"] == EXPECTED_DAILY_BARS
    assert item["bars_needed"] == EXPECTED_DAILY_BARS - 1
    assert item["requests"] == EXPECTED_PAGES_PER_INSTRUMENT
    assert item["earliest_available"] == "2025-11-01T16:00:00Z"
    assert item["latest_available"] == "2025-11-01T16:00:00Z"
    assert [window["start"] for window in item["missing"]] == ["2025-11-02T16:00:00Z"]
    assert [window["end"] for window in item["missing"]] == ["2026-11-01T00:00:00Z"]


def test_plan_only_endpoint_matches_the_accepted_plan_and_touches_no_upstream(
    backfill_client: TestClient, history_calls: list[int]
) -> None:
    """预览与受理用同一套计划：根数、请求数、来源逐项相同，且预览不起任务、不打上游。"""

    planned = backfill_client.post("/api/backtests/candle-plans", json=backfill_body())
    assert planned.status_code == 200, planned.text
    body = planned.json()
    assert body["total_bars"] == EXPECTED_DAILY_BARS * len(SPOT_INSTRUMENTS)
    assert body["total_requests"] == EXPECTED_PAGES_PER_INSTRUMENT * len(SPOT_INSTRUMENTS)
    assert [item["bars_needed"] for item in body["items"]] == [EXPECTED_DAILY_BARS] * len(
        SPOT_INSTRUMENTS
    )
    assert {item["data_source"] for item in body["items"]} == {SPOT_SOURCE}
    # 预览是读动作：没有上游请求，库里也没有多出一根。
    assert history_calls == [0]
    assert stored_bars("XAAPL-USDT", "1d", SPOT_SOURCE) == 0

    accepted = backfill_client.post("/api/backtests/candle-backfills", json=backfill_body())
    assert accepted.status_code == 202, accepted.text
    assert accepted.json()["plan"] == body


def test_plan_only_endpoint_does_not_need_a_backfill_queue(client: TestClient) -> None:
    """没有回填队列的进程也能算成本：预览不依赖受理侧的后台任务。"""

    sync_instruments([_spot_ref(inst_id) for inst_id in SPOT_INSTRUMENTS])
    planned = client.post("/api/backtests/candle-plans", json=backfill_body())

    assert planned.status_code == 200, planned.text
    assert planned.json()["total_bars"] == EXPECTED_DAILY_BARS * len(SPOT_INSTRUMENTS)


def test_plan_only_endpoint_rejects_an_unknown_instrument(client: TestClient) -> None:
    """不认识的标的明确报错，不猜、不跳过：跳过了用户会以为「已经补齐」。"""

    planned = client.post(
        "/api/backtests/candle-plans", json=backfill_body(instrument_ids=["NOPE-USDT"])
    )

    assert planned.status_code == 400, planned.text
    assert "未找到标的" in planned.json()["detail"]
