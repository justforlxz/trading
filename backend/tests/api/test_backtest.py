"""回测 API：发起、列表、排行、明细与删除，以及六条错误路径。

数据全部走业务写入路径（`sync_instruments` + `upsert_candles`），行情来源固定为
`okx_spot`：加密资产全天候交易，回测的单一数据源因此就是这只标的自己那一条序列。

断言只针对能从请求与库里复算出来的值：一笔多头交易在 `next_open` 下按下一根开盘价
成交，盈亏、逐腿贡献与排序都可以手算。
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import zip_longest
from math import sin

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.engine import Engine

from app.api.mapping import decimal_str
from app.api.schemas.common import DECIMAL_PATTERN
from app.backtest import BacktestEquityRow, BacktestRunRow, BacktestTradeRow
from app.core import Bar, Timeframe
from app.db import session_scope
from app.instrument import sync_instruments
from app.market import Candle, upsert_candles
from app.strategy import StrategyLinkedBacktestRow, create_version, get_version_by_id
from tests.factories.instruments import make_ref
from tests.factories.strategies import make_strategy

DAY = timedelta(days=1)
AS_OF = datetime(2026, 11, 10, 23, 0, tzinfo=UTC)
INSTRUMENTS = ("BTC-USDT", "ETH-USDT")
#: 六根日线放不下均线窗口：用一条固定价位的穿越规则，让进场与出场都落在窗口内，
#: 回测因此能读到已完成的交易（进场在 101 上方，出场跌回 101 下方）。
RULE: dict[str, object] = {
    "entry": {
        "logic": "and",
        "conditions": [
            {
                "left": {"indicator": "close", "output": "close"},
                "op": "cross_above",
                "right": {"value": 101},
            }
        ],
    },
    "exit": {
        "logic": "or",
        "conditions": [
            {
                "left": {"indicator": "close", "output": "close"},
                "op": "cross_below",
                "right": {"value": 101},
            }
        ],
    },
}
CLOSES = {
    "BTC-USDT": ["100", "102", "101", "103", "102", "100"],
    "ETH-USDT": ["50", "51", "50", "52", "51", "50"],
    # 版本之外的标的：用来验证「请求的标的不在版本里」这条错误路径。
    "SOL-USDT": ["10", "11", "12", "13", "14", "15"],
}
SOURCE = "okx_spot"
PAIR_PARAMS = {"reversion_window": 3, "strength_window": 2, "pair_count": 1}
WINDOW = {"start_date": "2026-11-05", "end_date": "2026-11-10"}


def seed_market(inst_ids: Sequence[str] = INSTRUMENTS, *, source: str = SOURCE) -> None:
    """标的走同步路径、日线走落库路径，形状与生产写入一致。"""

    sync_instruments(
        [
            make_ref(inst_id=inst_id, base_ccy=inst_id.split("-")[0], inst_category="1")
            for inst_id in inst_ids
        ]
    )
    for inst_id in inst_ids:
        closes = CLOSES[inst_id]
        opens = [AS_OF - DAY * (len(closes) - 1 - index) for index in range(len(closes))]
        upsert_candles(
            [
                Bar(
                    inst_id=inst_id,
                    timeframe=Timeframe.parse("1d"),
                    open_time=open_time,
                    open=Decimal(close),
                    high=Decimal(close),
                    low=Decimal(close),
                    close=Decimal(close),
                    volume=Decimal("10"),
                    confirm=True,
                    source=source,
                )
                for open_time, close in zip(opens, closes, strict=True)
            ]
        )


def seed_long_market(count: int = 70) -> dict[str, list[Decimal]]:
    """写入足够长的日线，让 MA20 与 MA60 都能形成完整窗口。"""

    sync_instruments(
        [
            make_ref(inst_id="BTC-USDT", base_ccy="BTC", inst_category="1"),
            make_ref(inst_id="ETH-USDT", base_ccy="ETH", inst_category="1"),
        ]
    )
    opens = [AS_OF - DAY * (count - 1 - index) for index in range(count)]
    closes = {
        "BTC-USDT": [Decimal("100") + Decimal("0.5") * index for index in range(count)],
        "ETH-USDT": [Decimal("50") + Decimal("0.25") * index for index in range(count)],
    }
    for inst_id, values in closes.items():
        upsert_candles(
            [
                Bar(
                    inst_id=inst_id,
                    timeframe=Timeframe.parse("1d"),
                    open_time=open_time,
                    open=value,
                    high=value,
                    low=value,
                    close=value,
                    volume=Decimal("10"),
                    confirm=True,
                    source=SOURCE,
                )
                for open_time, value in zip(opens, values, strict=True)
            ]
        )
    return closes


def seed_wave_market(
    inst_ids: Sequence[str] = ("BTC-USDT",),
    *,
    count: int = 120,
    bar: str = "1d",
    period: float = 8.0,
    amplitude: float = 6.0,
    noise: float = 0.0,
) -> str:
    """写入一条来回摆动的行情，返回第一根 K 线的业务日。

    条件在区间里多次穿越，回测因此能读到多笔已完成的交易。各标的共用同一个相位与
    振幅、只有基准价不同：条件对每个标的独立求值，成交笔数由各自的穿越次数决定。
    """

    sync_instruments(
        [
            make_ref(inst_id=inst_id, base_ccy=inst_id.split("-")[0], inst_category="1")
            for inst_id in inst_ids
        ]
    )
    timeframe = Timeframe.parse(bar)
    step = timedelta(seconds=timeframe.seconds)
    for offset, inst_id in enumerate(inst_ids):
        base = 100 + 10 * offset
        closes = [
            Decimal(f"{base + amplitude * sin(index / period) + noise * sin(index * 1.7):.4f}")
            for index in range(count)
        ]
        upsert_candles(
            [
                Bar(
                    inst_id=inst_id,
                    timeframe=timeframe,
                    open_time=AS_OF - step * (count - 1 - index),
                    open=value,
                    high=value,
                    low=value,
                    close=value,
                    volume=Decimal("10"),
                    confirm=True,
                    source=SOURCE,
                )
                for index, value in enumerate(closes)
            ]
        )
    return (AS_OF - step * (count - 1)).date().isoformat()


def close_condition(op: str, value: float) -> dict[str, object]:
    """「收盘价与一个常量比较」的条件行。"""

    return {
        "left": {"indicator": "close", "output": "close"},
        "op": op,
        "right": {"value": value},
    }


def threshold_rule(entry: float, exit_: float) -> dict[str, object]:
    """收盘价上穿 `entry` 进场、下穿 `exit_` 出场。"""

    return {
        "entry": {"logic": "and", "conditions": [close_condition("cross_above", entry)]},
        "exit": {"logic": "or", "conditions": [close_condition("cross_below", exit_)]},
    }


def keltner_rule(mult: float) -> dict[str, object]:
    """收盘价上穿肯特纳通道上轨进场、跌回上轨下方出场；`mult` 是通道倍数。

    进场与出场都挂在上轨上：通道倍数一变，穿越的时刻与笔数都会跟着变，参数是否真的
    参与计算因此可以直接从成交上看出来。
    """

    return {
        "entry": {
            "logic": "and",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_above",
                    "right": {"indicator": "keltner", "output": "upper", "mult": mult},
                }
            ],
        },
        "exit": {
            "logic": "or",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_below",
                    "right": {"indicator": "keltner", "output": "upper", "mult": mult},
                }
            ],
        },
    }


def trade_timeline(client: TestClient, run_id: str) -> list[tuple[str, str, str]]:
    """一次运行的成交时刻与方向；用来逐笔对照两条回测是否不同。"""

    detail = client.get(f"/api/backtests/{run_id}").json()
    return [(trade["entry_time"], trade["exit_time"], trade["side"]) for trade in detail["trades"]]


@pytest.fixture()
def version_id(client: TestClient) -> str:
    """一个相对价值版本：两只加密现货、三日回看窗口，区间与行情逐根对齐。"""

    seed_market()
    return make_strategy(
        name="BTC/ETH 相对价值",
        category="relative_value",
        direction="long_short",
        rule=RULE,
        params=PAIR_PARAMS,
        inst_ids=list(INSTRUMENTS),
    ).current_version_id


def payload(version_id: str, **overrides: object) -> dict[str, object]:
    """一份可以原样重放的请求；默认只跑 BTC 一条腿。"""

    body: dict[str, object] = {
        "strategy_version_id": version_id,
        "targets": {"mode": "single", "inst_ids": ["BTC-USDT"], "group": None},
        "bar": "1d",
        **WINDOW,
        "initial_capital": "10000",
        "quote_currency": "USDT",
        "position_size": "10000",
        "max_position_pct": "1",
        "costs": {
            "maker_fee_bps": "2",
            "taker_fee_bps": "10",
            "slippage_bps": "5",
            "spread_bps": "2",
        },
        "funding_enabled": True,
        "execution_model": "next_open",
        "data_source": SOURCE,
    }
    body.update(overrides)
    return body


def run_single(client: TestClient, version_id: str, **overrides: object) -> dict[str, object]:
    created = client.post("/api/backtests", json=payload(version_id, **overrides))
    assert created.status_code == 202, created.text
    return created.json()


def test_create_backtest_returns_a_succeeded_run(client: TestClient, version_id: str) -> None:
    summary = run_single(client, version_id)

    assert summary["status"] == "succeeded"
    assert summary["inst_id"] == "BTC-USDT"
    assert summary["inst_type"] == "SPOT"
    assert summary["symbol_count"] == 1
    assert summary["data_source"] == SOURCE
    assert summary["strategy_version_id"] == version_id
    assert summary["params"] == PAIR_PARAMS
    assert summary["start_date"] == WINDOW["start_date"]
    assert summary["end_date"] == WINDOW["end_date"]

    metrics = summary["metrics"]
    assert metrics["initial_capital"] == "10000"
    # 结束日 23:59:59Z 收在最后一根日线（11-10 23:00Z）上，曲线覆盖全部六根。
    assert float(metrics["final_capital"]) > 0
    assert metrics["trade_count"] >= 1


def test_create_backtest_uses_next_open_and_charges_costs(
    client: TestClient, version_id: str
) -> None:
    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()

    trade = body["trades"][0]
    # 建仓价 = 该根开盘价 × (1 + 滑点 + 半价差)：5 bp + 1 bp = 6 bp。开盘价取行情里
    # 的某一根，因此逐根比对，只要求命中其中一个（不假设策略在第几根建仓）。
    markup = Decimal(1) + Decimal("6") / Decimal("10000")
    candidates = {Decimal(close) * markup for close in CLOSES["BTC-USDT"]}
    assert Decimal(trade["entry_price"]) in candidates
    assert Decimal(trade["fee"]) > 0
    assert trade["funding"] is None
    assert trade["product_key"] == "BTC"
    assert trade["side"] == "long"

    # 成本确实进了净值：零成本重跑得到更高的收益。
    zero_costs = {
        "maker_fee_bps": "0",
        "taker_fee_bps": "0",
        "slippage_bps": "0",
        "spread_bps": "0",
    }
    free = run_single(client, version_id, costs=zero_costs)
    assert Decimal(free["metrics"]["total_return_pct"]) > Decimal(
        summary["metrics"]["total_return_pct"]
    )


def test_detail_exposes_portfolio_summary_and_legs(client: TestClient, version_id: str) -> None:
    summary = run_single(client, version_id)
    body = client.get(f"/api/backtests/{summary['run_id']}").json()

    portfolio = body["portfolio"]

    legs = body["legs"]
    assert legs, "该区间应当至少成交一条腿"
    assert [leg["product_key"] for leg in legs] == ["BTC"]
    assert {leg["side"] for leg in legs} == {"long"}
    assert legs[0]["trade_count"] == summary["metrics"]["trade_count"]
    # 贡献是该腿盈亏占初始资金的百分比；初始资金 10000，因此盈亏 = 贡献 × 100。
    leg_pnl = Decimal(legs[0]["pnl"])
    assert abs(
        Decimal(legs[0]["contribution_pct"]) - leg_pnl / Decimal("10000") * Decimal(100)
    ) < Decimal("1e-9")

    # 组合级多空合计：只有多头腿，因此空腿合计为 0。
    assert Decimal(portfolio["long_pnl"]) == leg_pnl
    assert Decimal(portfolio["short_pnl"]) == 0
    assert Decimal(portfolio["net_exposure"]) >= 0

    # 逐笔交易与曲线都在，且曲线按时间升序。
    times = [point["time"] for point in body["equity_curve"]]
    assert times == sorted(times)
    assert len(times) == 6


def test_detail_returns_the_original_request(client: TestClient, version_id: str) -> None:
    sent = payload(version_id, initial_capital="20000")
    created = client.post("/api/backtests", json=sent)
    assert created.status_code == 202, created.text

    body = client.get(f"/api/backtests/{created.json()['run_id']}").json()
    assert body["request"] == sent
    assert body["run"]["params"] == PAIR_PARAMS


def test_list_and_ranking_read_back_both_instruments(client: TestClient, version_id: str) -> None:
    payloads = [payload(version_id, targets={"mode": "list", "inst_ids": ["BTC-USDT", "ETH-USDT"]})]
    created = client.post("/api/backtests", json=payloads[0])
    assert created.status_code == 202, created.text

    listing = client.get("/api/backtests", params={"data_source": SOURCE})
    assert listing.status_code == 200, listing.text
    items = listing.json()["items"]
    assert {item["inst_id"] for item in items} == set(INSTRUMENTS)
    assert all(item["params"] == PAIR_PARAMS for item in items)
    assert listing.json()["total"] == 2

    # 其他数据源看不到这两条：不做跨源聚合。
    other = client.get("/api/backtests", params={"data_source": "okx_swap"})
    assert other.json()["total"] == 0

    ranking = client.get(
        "/api/backtests/ranking",
        params={"data_source": SOURCE, "metric": "total_return_pct"},
    )
    assert ranking.status_code == 200, ranking.text
    rows = ranking.json()["items"]
    assert len(rows) == 2
    assert all(row["params"] == PAIR_PARAMS for row in rows)
    assert len({row["run_id"] for row in rows}) == 2
    returns = [Decimal(row["total_return_pct"]) for row in rows]
    assert returns == sorted(returns, reverse=True)

    by_drawdown = client.get(
        "/api/backtests/ranking",
        params={"data_source": SOURCE, "metric": "max_drawdown_pct"},
    )
    drawdowns = [Decimal(row["max_drawdown_pct"]) for row in by_drawdown.json()["items"]]
    # 回撤是正数幅度，按它排序时最小的排在最前。
    assert drawdowns == sorted(drawdowns)


def test_list_and_ranking_distinguish_parameter_combinations(
    client: TestClient, version_id: str
) -> None:
    """换参数重跑是另一条结果：列表、排名与详情都带上该次运行实际使用的参数。"""

    baseline = run_single(client, version_id)
    changed_params = {"reversion_window": 2, "strength_window": 2, "pair_count": 1}
    version = get_version_by_id(version_id)
    assert version is not None
    changed_version = create_version(
        version.strategy_id,
        {"parameters": changed_params, "change_note": "换参数"},
    )
    assert changed_version is not None
    changed = run_single(client, changed_version.current_version_id)

    items = client.get("/api/backtests", params={"data_source": SOURCE}).json()["items"]
    listed = {item["run_id"]: item["params"] for item in items}
    assert listed[baseline["run_id"]] == PAIR_PARAMS
    assert listed[changed["run_id"]] == changed_params

    rows = client.get(
        "/api/backtests/ranking",
        params={"data_source": SOURCE, "metric": "total_return_pct"},
    ).json()["items"]
    ranked = {row["run_id"]: row["params"] for row in rows}
    assert ranked[baseline["run_id"]] == PAIR_PARAMS
    assert ranked[changed["run_id"]] == changed_params

    detail = client.get(f"/api/backtests/{changed['run_id']}").json()
    assert detail["run"]["params"] == changed_params


def test_delete_removes_the_run(client: TestClient, version_id: str) -> None:
    summary = run_single(client, version_id)
    deleted = client.delete(f"/api/backtests/{summary['run_id']}")
    assert deleted.status_code == 204, deleted.text

    assert client.get(f"/api/backtests/{summary['run_id']}").status_code == 404
    assert client.delete(f"/api/backtests/{summary['run_id']}").status_code == 404
    assert client.get("/api/backtests", params={"data_source": SOURCE}).json()["total"] == 0


def test_unknown_version_is_404(client: TestClient, version_id: str) -> None:
    response = client.post("/api/backtests", json=payload("sv_missing"))
    assert response.status_code == 404
    assert "sv_missing" in response.json()["detail"]


def test_category_without_template_is_400(client: TestClient, version_id: str) -> None:
    custom = make_strategy(
        name="自定义类别",
        category="custom_rules",
        params=PAIR_PARAMS,
        inst_ids=list(INSTRUMENTS),
    )
    response = client.post("/api/backtests", json=payload(custom.current_version_id))
    assert response.status_code == 400
    assert "没有对应的回测模板" in response.json()["detail"]


def test_bar_must_match_the_version(client: TestClient, version_id: str) -> None:
    response = client.post("/api/backtests", json=payload(version_id, bar="1h"))
    assert response.status_code == 400
    assert "周期" in response.json()["detail"]


def test_target_outside_the_version_is_400(client: TestClient, version_id: str) -> None:
    seed_market(("SOL-USDT",))
    response = client.post(
        "/api/backtests",
        json=payload(version_id, targets={"mode": "single", "inst_ids": ["SOL-USDT"]}),
    )
    assert response.status_code == 400
    assert "不在策略版本" in response.json()["detail"]


def test_missing_candles_are_400(client: TestClient, version_id: str) -> None:
    """该来源没有同步过行情：400 说清是哪个标的、来源给错了，不伪装成零交易结果。

    回测不再先跑模板回放，缺行情的判定统一走逐标的的读取路径（与批量里第二个标的
    缺行情同一条），因此这里从 503 变成 400，说明文字更具体。
    """

    response = client.post("/api/backtests", json=payload(version_id, data_source="okx_swap"))
    assert response.status_code == 400
    assert "K 线" in response.json()["detail"]
    assert "okx_swap" in response.json()["detail"]


def test_sizing_cap_limits_the_weight(client: TestClient, version_id: str) -> None:
    """仓位上限压住策略权重：每笔金额 2000 / 初始资金 10000 = 0.2。"""

    capped = run_single(
        client,
        version_id,
        initial_capital="10000",
        position_size="2000",
        max_position_pct="1",
    )
    full = run_single(
        client,
        version_id,
        initial_capital="10000",
        position_size="10000",
        max_position_pct="1",
    )
    assert capped["run_id"] != full["run_id"]

    capped_detail = client.get(f"/api/backtests/{capped['run_id']}").json()
    full_detail = client.get(f"/api/backtests/{full['run_id']}").json()
    # 逐笔交易里混着逐根调仓的碎单，求和不再等于建仓数量；目标敞口直接反映被压住的
    # 权重：每笔金额 2000 / 初始资金 10000 = 0.2，满仓是 1。
    assert Decimal(capped_detail["portfolio"]["net_exposure"]) == Decimal("0.2")
    assert Decimal(full_detail["portfolio"]["net_exposure"]) == Decimal("1")


def test_invalid_sizing_is_400(client: TestClient, version_id: str) -> None:
    for overrides in (
        {"max_position_pct": "0"},
        {"max_position_pct": "1.5"},
        {"position_size": "0"},
        {"initial_capital": "0"},
    ):
        response = client.post("/api/backtests", json=payload(version_id, **overrides))
        assert response.status_code == 400, (overrides, response.text)


def test_unknown_run_detail_is_404(client: TestClient) -> None:
    assert client.get("/api/backtests/bt_missing").status_code == 404


def test_batch_failure_leaves_no_partial_rows(client: TestClient) -> None:
    """批量里第二个标的没有该数据源的行情：整批失败，库里不留前一个标的的结果。

    这条用例是「一次请求先在内存里算完、再一个事务落库」的回归网：此前实现按标的逐个
    提交，BTC 已经写进库、ETH 才报错，重试会写出重复记录。
    """

    # 标的都在，但只有 BTC 有 `okx_spot` 日线：ETH 的行情放在另一个来源里。
    sync_instruments(
        [
            make_ref(inst_id="BTC-USDT", base_ccy="BTC", inst_category="1"),
            make_ref(inst_id="ETH-USDT", base_ccy="ETH", inst_category="1"),
        ]
    )
    for inst_id, source in (("BTC-USDT", SOURCE), ("ETH-USDT", "okx_swap")):
        closes = CLOSES[inst_id]
        opens = [AS_OF - DAY * (len(closes) - 1 - index) for index in range(len(closes))]
        upsert_candles(
            [
                Bar(
                    inst_id=inst_id,
                    timeframe=Timeframe.parse("1d"),
                    open_time=open_time,
                    open=Decimal(close),
                    high=Decimal(close),
                    low=Decimal(close),
                    close=Decimal(close),
                    volume=Decimal("10"),
                    confirm=True,
                    source=source,
                )
                for open_time, close in zip(opens, closes, strict=True)
            ]
        )

    strategy = make_strategy(
        name="BTC/ETH 相对价值",
        category="relative_value",
        direction="long_short",
        rule=RULE,
        params=PAIR_PARAMS,
        inst_ids=INSTRUMENTS,
    )

    body = payload(
        strategy.current_version_id,
        targets={"mode": "list", "inst_ids": ["BTC-USDT", "ETH-USDT"]},
    )
    response = client.post("/api/backtests", json=body)
    assert response.status_code == 400, response.text
    assert "ETH-USDT" in response.json()["detail"]

    listing = client.get("/api/backtests", params={"data_source": SOURCE}).json()
    assert listing["total"] == 0, "失败的批量请求不能在库里留下半批结果"


def test_create_writes_the_strategy_link_and_returns_run_ids(
    client: TestClient, version_id: str
) -> None:
    """批量创建返回全部运行标识与等权组合净值，并写入正式版本关联。"""

    created = client.post(
        "/api/backtests",
        json=payload(
            version_id,
            targets={"mode": "list", "inst_ids": ["BTC-USDT", "ETH-USDT"]},
        ),
    )
    assert created.status_code == 202, created.text
    body = created.json()

    assert len(body["run_ids"]) == 2
    assert body["run_id"] == body["run_ids"][0]
    assert body["combination"] == "equal_weight"
    assert "等权" in body["combination_note"]
    assert [point["time"] for point in body["group_equity"]] == sorted(
        point["time"] for point in body["group_equity"]
    )
    assert len(body["group_equity"]) == 6
    assert body["group_equity"][0]["nav"] == "1"

    with session_scope() as session:
        linked = {
            row.backtest_run_id: row.strategy_version_id
            for row in session.scalars(
                select(StrategyLinkedBacktestRow).where(
                    StrategyLinkedBacktestRow.backtest_run_id.in_(body["run_ids"])
                )
            )
        }
    assert linked == {run_id: version_id for run_id in body["run_ids"]}


def test_chart_candles_and_markers_come_from_saved_results(
    client: TestClient, version_id: str
) -> None:
    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}").json()
    response = client.get(f"/api/backtests/{summary['run_id']}/chart")

    assert response.status_code == 200, response.text
    chart = response.json()
    assert chart["run_id"] == summary["run_id"]
    assert chart["inst_id"] == "BTC-USDT"
    assert chart["bar"] == "1d"
    assert chart["data_source"] == SOURCE
    assert [item["time"] for item in chart["candles"]] == [
        item["time"] for item in detail["equity_curve"]
    ]
    assert all(item["is_complete"] is True for item in chart["candles"])
    assert all(item["source"] == SOURCE for item in chart["candles"])

    trades = detail["trades"]
    assert len({item["trade_id"] for item in trades}) == len(trades)
    markers = chart["markers"]
    assert len(markers) == 2 * len(trades)
    entries = [item for item in markers if item["kind"] == "entry"]
    exits = [item for item in markers if item["kind"] == "exit"]
    assert {item["trade_id"]: item["time"] for item in entries} == {
        item["trade_id"]: item["entry_time"] for item in trades
    }
    assert {item["trade_id"]: item["time"] for item in exits} == {
        item["trade_id"]: item["exit_time"] for item in trades
    }
    assert {item["trade_id"]: item["price"] for item in entries} == {
        item["trade_id"]: item["entry_price"] for item in trades
    }
    assert {item["trade_id"]: item["price"] for item in exits} == {
        item["trade_id"]: item["exit_price"] for item in trades
    }
    assert all(item["pnl"] is None and item["reason"] is None for item in entries)
    assert [item["pnl"] for item in exits] == [item["pnl"] for item in trades]
    assert [item["reason"] for item in exits] == [item["reason"] for item in trades]
    for trade in trades:
        entry_side = "buy" if trade["side"] == "long" else "sell"
        assert (
            next(item for item in entries if item["trade_id"] == trade["trade_id"])["side"]
            == entry_side
        )

    assert [item["name"] for item in chart["overlays"]] == ["MA20", "MA60"]


def test_chart_overlays_match_the_saved_candles(client: TestClient) -> None:
    closes = seed_long_market()
    strategy = make_strategy(
        name="长窗口相对价值",
        category="relative_value",
        direction="long_short",
        rule=RULE,
        params=PAIR_PARAMS,
        inst_ids=list(INSTRUMENTS),
    )
    start = (AS_OF - DAY * 69).date().isoformat()
    created = client.post(
        "/api/backtests",
        json=payload(strategy.current_version_id, start_date=start),
    )
    assert created.status_code == 202, created.text

    chart = client.get(f"/api/backtests/{created.json()['run_id']}/chart").json()
    assert len(chart["candles"]) == 70
    ma20 = next(item for item in chart["overlays"] if item["name"] == "MA20")
    ma60 = next(item for item in chart["overlays"] if item["name"] == "MA60")
    assert len(ma20["points"]) == 51
    assert len(ma60["points"]) == 11
    expected = sum(closes["BTC-USDT"][-20:], Decimal(0)) / Decimal(20)
    assert ma20["points"][-1]["value"] == decimal_str(expected)


def test_equity_returns_drawdown_and_a_null_benchmark(client: TestClient, version_id: str) -> None:
    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}").json()
    response = client.get(f"/api/backtests/{summary['run_id']}/equity")

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["benchmark"] is None
    assert [item["time"] for item in body["points"]] == [
        item["time"] for item in detail["equity_curve"]
    ]
    assert all(item["benchmark_equity"] is None for item in body["points"])

    peak = Decimal(detail["run"]["metrics"]["initial_capital"])
    for item in body["points"]:
        value = Decimal(item["equity"])
        peak = max(peak, value)
        expected = (value - peak) / peak
        assert abs(Decimal(item["drawdown"]) - expected) < Decimal("1e-12")


def test_replay_points_are_contiguous_and_trade_events_use_the_same_index(
    client: TestClient, version_id: str
) -> None:
    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}").json()
    replay = client.get(f"/api/backtests/{summary['run_id']}/replay")

    assert replay.status_code == 200, replay.text
    body = replay.json()
    points = body["points"]
    assert body["bar"] == "1d"
    assert [item["index"] for item in points] == list(range(len(points)))
    assert len(points) == len(detail["equity_curve"])
    assert [item["time"] for item in points] == [item["time"] for item in detail["equity_curve"]]
    assert all(item["close"] is not None for item in points)
    assert all({"ma20", "ma60"} <= set(item["indicators"]) for item in points)

    index_by_time = {item["time"]: item["index"] for item in points}
    events = body["trades"]
    assert len(events) == 2 * len(detail["trades"])
    for trade in detail["trades"]:
        entry = next(
            item
            for item in events
            if item["trade_id"] == trade["trade_id"] and item["kind"] == "entry"
        )
        exit_ = next(
            item
            for item in events
            if item["trade_id"] == trade["trade_id"] and item["kind"] == "exit"
        )
        assert entry["index"] == index_by_time[trade["entry_time"]]
        assert exit_["index"] == index_by_time[trade["exit_time"]]
        assert entry["price"] == trade["entry_price"]
        assert exit_["price"] == trade["exit_price"]


def test_trade_filters_and_pagination(client: TestClient, version_id: str) -> None:
    """整笔交易视图：方向、盈亏结果与标的三项筛选与分页仍按一笔交易一行。"""

    summary = run_single(client, version_id)
    trades = client.get(
        f"/api/backtests/{summary['run_id']}/trades", params={"view": "trade"}
    ).json()
    all_items = trades["items"]

    for side in ("long", "short"):
        filtered = client.get(
            f"/api/backtests/{summary['run_id']}/trades", params={"side": side, "view": "trade"}
        ).json()
        assert filtered["items"] == [item for item in all_items if item["side"] == side]
        assert filtered["total"] == len(filtered["items"])

    for result in ("profit", "loss"):
        filtered = client.get(
            f"/api/backtests/{summary['run_id']}/trades", params={"result": result, "view": "trade"}
        ).json()
        expected = [
            item
            for item in all_items
            if (
                Decimal(item["net_pnl"]) > 0 if result == "profit" else Decimal(item["net_pnl"]) < 0
            )
        ]
        assert filtered["items"] == expected

    filtered = client.get(
        f"/api/backtests/{summary['run_id']}/trades",
        params={"inst_id": "ETH-USDT", "view": "trade"},
    ).json()
    assert filtered["items"] == []
    assert filtered["total"] == 0

    page = client.get(
        f"/api/backtests/{summary['run_id']}/trades",
        params={"limit": 1, "offset": 1, "view": "trade"},
    ).json()
    assert page["items"] == all_items[1:2]
    assert page["total"] == len(all_items)
    assert (page["limit"], page["offset"]) == (1, 1)


@contextmanager
def _count_statements() -> Iterator[list[str]]:
    """数一次请求发到库里的 SQL；用来证明分页在库里做，而不是取全量再切片。"""

    issued: list[str] = []

    def _record(
        _conn: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        issued.append(statement)

    event.listen(Engine, "before_cursor_execute", _record)
    try:
        yield issued
    finally:
        event.remove(Engine, "before_cursor_execute", _record)


def test_trade_fills_paginate_one_leg_per_row(client: TestClient, version_id: str) -> None:
    """默认视图一腿一行：`total` 是成交腿数（交易笔数的两倍），不是交易笔数。

    每行仍带着整笔交易的字段（`entry_time` / `side` / `qty` / `entry_price` /
    `exit_time` / `exit_price` / `pnl`），老调用方读的还是这些字段；`kind` /
    `direction` / `time` / `price` / `amount` 描述这一腿。
    """

    summary = run_single(client, version_id)
    run_id = summary["run_id"]
    detail = client.get(f"/api/backtests/{run_id}").json()
    legs = 2 * len(detail["trades"])
    assert legs >= 2, "该场景至少要有一笔完成交易，否则验不出分页"

    body = client.get(f"/api/backtests/{run_id}/trades", params={"limit": 1, "offset": 0}).json()

    assert body["view"] == "fill"
    assert body["total"] == legs
    assert (body["limit"], body["offset"]) == (1, 0)
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item["kind"] in {"entry", "exit"}
    assert item["direction"] in {"buy", "sell"}
    assert item["time"] is not None
    assert item["amount"] == decimal_str(Decimal(item["price"]) * Decimal(item["qty"]))
    for field in ("entry_time", "side", "qty", "entry_price", "exit_time", "exit_price", "pnl"):
        assert item[field] is not None


def test_trade_fill_pages_do_not_overlap_and_reach_the_last_leg(
    client: TestClient, version_id: str
) -> None:
    """逐页翻到底：不重不漏，顺序按「成交时刻 → 交易标识 → 腿」稳定。"""

    summary = run_single(client, version_id)
    run_id = summary["run_id"]
    detail = client.get(f"/api/backtests/{run_id}").json()
    legs = 2 * len(detail["trades"])

    collected: list[dict[str, object]] = []
    offset = 0
    while True:
        page = client.get(
            f"/api/backtests/{run_id}/trades", params={"limit": 1, "offset": offset}
        ).json()
        if not page["items"]:
            break
        assert page["total"] == legs
        collected.extend(page["items"])
        offset += len(page["items"])

    assert len(collected) == legs
    keys = [(item["time"], item["trade_id"], item["kind"]) for item in collected]
    assert keys == sorted(keys)
    assert len(set(keys)) == legs
    # 每笔完整交易正好两条腿，且一进一出：翻页没有把哪条腿拆散或翻倍。
    by_trade: dict[str, list[str]] = {}
    for item in collected:
        by_trade.setdefault(item["trade_id"], []).append(item["kind"])
    assert len(by_trade) == len(detail["trades"])
    assert all(sorted(kinds) == ["entry", "exit"] for kinds in by_trade.values())


def test_trade_pages_are_cut_by_sql_not_in_memory(client: TestClient, version_id: str) -> None:
    """分页由 SQL 的 LIMIT/OFFSET 完成：没有任何一条语句把交易表整表读出来。"""

    summary = run_single(client, version_id)
    with _count_statements() as issued:
        body = client.get(
            f"/api/backtests/{summary['run_id']}/trades", params={"limit": 2, "offset": 1}
        ).json()

    assert (body["limit"], body["offset"]) == (2, 1)
    page_statements = [statement for statement in issued if " LIMIT " in statement.upper()]
    assert len(page_statements) == 1
    assert "backtest_trades" in page_statements[0]
    assert " OFFSET " in page_statements[0].upper()
    whole_table = [
        statement
        for statement in issued
        if "backtest_trades" in statement
        and " LIMIT " not in statement.upper()
        and "COUNT(" not in statement.upper()
    ]
    assert whole_table == []


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"limit": 0}, "limit"),
        ({"limit": 9999}, "limit"),
        ({"offset": -1}, "offset"),
        ({"view": "legs"}, "view"),
    ],
)
def test_trade_pagination_rejects_out_of_range_parameters(
    client: TestClient, params: dict[str, object], field: str
) -> None:
    """非法分页参数一律 422，并指出是哪一项（`loc` 带着参数名）。"""

    response = client.get("/api/backtests/bt_missing/trades", params=params)

    assert response.status_code == 422, response.text
    locations = [detail["loc"] for detail in response.json()["detail"]]
    assert ["query", field] in locations


def test_trade_view_keeps_one_row_per_trade(client: TestClient, version_id: str) -> None:
    """`view=trade` 回到一笔交易一行：字段与分页口径与改动前一致。"""

    summary = run_single(client, version_id)
    run_id = summary["run_id"]
    detail = client.get(f"/api/backtests/{run_id}").json()
    total = len(detail["trades"])

    body = client.get(f"/api/backtests/{run_id}/trades", params={"view": "trade"}).json()

    assert body["view"] == "trade"
    assert body["total"] == total
    assert len(body["items"]) == total
    # 整笔交易视图里没有「哪一腿」，腿字段一律为空。
    assert all(item["kind"] is None for item in body["items"])
    assert all(item["time"] is None for item in body["items"])
    entry_times = [item["entry_time"] for item in body["items"]]
    assert entry_times == sorted(entry_times)
    assert {item["trade_id"] for item in body["items"]} == {
        item["trade_id"] for item in detail["trades"]
    }


def test_trade_csv_has_bom_fixed_columns_and_escaping(client: TestClient, version_id: str) -> None:
    summary = run_single(client, version_id)
    run_id = summary["run_id"]
    detail = client.get(f"/api/backtests/{run_id}").json()
    with session_scope() as session:
        row = session.scalars(
            select(BacktestTradeRow).where(BacktestTradeRow.run_id == run_id)
        ).first()
        assert row is not None
        row.reason = "原因,含逗号"

    response = client.get(f"/api/backtests/{run_id}/trades.csv")
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\xef\xbb\xbf")
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig"))))
    assert rows[0] == [
        "标的",
        "方向",
        "开仓时间",
        "开仓价",
        "平仓时间",
        "平仓价",
        "数量",
        "手续费",
        "资金费",
        "滑点",
        "净盈亏",
        "退出原因",
    ]
    assert len(rows) - 1 == len(detail["trades"])
    trade = detail["trades"][0]
    assert rows[1] == [
        trade["inst_id"],
        "多头" if trade["side"] == "long" else "空头",
        trade["entry_time"],
        trade["entry_price"],
        trade["exit_time"],
        trade["exit_price"],
        trade["qty"],
        trade["fee"],
        "",
        trade["slippage"],
        decimal_str(Decimal(trade["pnl"]) - Decimal(trade["fee"])),
        "原因,含逗号",
    ]

    filtered = client.get(f"/api/backtests/{run_id}/trades.csv", params={"side": "short"})
    filtered_rows = list(csv.reader(io.StringIO(filtered.content.decode("utf-8-sig"))))
    assert filtered_rows[0] == rows[0]
    assert len(filtered_rows) - 1 == len(
        [item for item in detail["trades"] if item["side"] == "short"]
    )


def test_decimal_strings_fit_the_contract_precision() -> None:
    """价格连乘得到的长小数必须以契约允许的 12 位小数返回。

    真实行情价格带有两位小数，乘以数量与费率后有效数字会超过 12 位；直接把它们
    放进响应模型会触发 `DecimalString` 的格式校验，接口变成 500。
    """

    text = decimal_str(Decimal("34.83944749157491500000000001"))

    assert re.fullmatch(DECIMAL_PATTERN, text)
    assert text == "34.839447491575"


def test_repeating_the_same_request_returns_the_same_run(
    client: TestClient, version_id: str
) -> None:
    """同一份配置提交两次：回到同一条运行，不重算、不新写一条。"""

    first = run_single(client, version_id)
    second = run_single(client, version_id)

    assert second["run_id"] == first["run_id"]
    assert second["metrics"] == first["metrics"]
    assert second["created_at"] == first["created_at"]
    assert second["finished_at"] == first["finished_at"]

    with session_scope() as session:
        result_hash = session.get(BacktestRunRow, first["run_id"]).result_hash
        same = session.scalars(
            select(BacktestRunRow.run_id).where(BacktestRunRow.result_hash == result_hash)
        ).all()
        trade_rows = session.scalar(
            select(func.count())
            .select_from(BacktestTradeRow)
            .where(BacktestTradeRow.run_id == first["run_id"])
        )
    assert list(same) == [first["run_id"]], "同一份配置在库里只该有一条运行"
    assert trade_rows == len(client.get(f"/api/backtests/{first['run_id']}").json()["trades"])


def test_equity_covers_every_saved_candle(client: TestClient, version_id: str) -> None:
    """权益序列逐根 K 线一个点：长度等于窗口内落库的 K 线根数。"""

    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}").json()
    curve = client.get(f"/api/backtests/{summary['run_id']}/equity").json()["points"]

    with session_scope() as session:
        candles = session.scalar(
            select(func.count())
            .select_from(Candle)
            .where(Candle.symbol == "BTC-USDT", Candle.bar == "1d", Candle.source == SOURCE)
        )
        equity_rows = session.scalar(
            select(func.count())
            .select_from(BacktestEquityRow)
            .where(BacktestEquityRow.run_id == summary["run_id"])
        )

    assert equity_rows == candles == len(CLOSES["BTC-USDT"])
    assert len(detail["equity_curve"]) == equity_rows
    assert len(curve) == equity_rows


def test_missing_candles_detail_names_window_count_and_earliest_bar(
    client: TestClient,
) -> None:
    """缺数据不是空结果：说清哪个标的、缺多少根、库里有没有、先去回填。"""

    sync_instruments(
        [
            make_ref(inst_id="BTC-USDT", base_ccy="BTC", inst_category="1"),
            make_ref(inst_id="ETH-USDT", base_ccy="ETH", inst_category="1"),
        ]
    )
    closes = CLOSES["BTC-USDT"]
    opens = [AS_OF - DAY * (len(closes) - 1 - index) for index in range(len(closes))]
    upsert_candles(
        [
            Bar(
                inst_id="BTC-USDT",
                timeframe=Timeframe.parse("1d"),
                open_time=open_time,
                open=Decimal(close),
                high=Decimal(close),
                low=Decimal(close),
                close=Decimal(close),
                volume=Decimal("10"),
                confirm=True,
                source=SOURCE,
            )
            for open_time, close in zip(opens, closes, strict=True)
        ]
    )
    strategy = make_strategy(
        name="BTC/ETH 相对价值",
        category="relative_value",
        direction="long_short",
        rule=RULE,
        params=PAIR_PARAMS,
        inst_ids=INSTRUMENTS,
    )
    response = client.post(
        "/api/backtests",
        json=payload(
            strategy.current_version_id,
            targets={"mode": "list", "inst_ids": ["BTC-USDT", "ETH-USDT"]},
        ),
    )

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "ETH-USDT" in detail
    assert "2026-11-05 ~ 2026-11-10" in detail
    assert "缺 6 根" in detail
    assert "库里没有该标的的 1d okx_spot K 线" in detail
    assert "POST /api/backtests/candle-backfills" in detail


def test_legacy_okx_source_points_at_the_stored_source(client: TestClient) -> None:
    """`okx` 是不区分形态的旧来源，库里没有这种行：必须指出该改成哪个来源。

    读取用原始 `data_source`（`okx`），而缺数据说明若按标的类别解析成 `okx_spot` 去统计，
    就会写出「缺 0 根 / 窗口内没有缺口 / 请先回填」——一句话里自相矛盾，而且照做也无效
    （回填只会写 `okx_spot` / `okx_swap`，这次读取用的还是 `okx`）。
    """

    sync_instruments(
        [
            make_ref(inst_id="BTC-USDT", base_ccy="BTC", inst_category="1"),
            make_ref(inst_id="ETH-USDT", base_ccy="ETH", inst_category="1"),
        ]
    )
    # BTC 带 `okx` 行，让策略回放能跑通；ETH 只有 `okx_spot` 行，本次请求读不到。
    # 行情对齐到日线网格（16:00Z），这样按 `okx_spot` 统计时「一根不缺」——修复前
    # 就会写出「缺 0 根 … 请先回填」这句自相矛盾的话。
    for inst_id, candle_source in (("BTC-USDT", "okx"), ("ETH-USDT", SOURCE)):
        closes = CLOSES[inst_id]
        opens = [
            datetime(2026, 11, 5, 16, 0, tzinfo=UTC) + DAY * index for index in range(len(closes))
        ]
        upsert_candles(
            [
                Bar(
                    inst_id=inst_id,
                    timeframe=Timeframe.parse("1d"),
                    open_time=open_time,
                    open=Decimal(close),
                    high=Decimal(close),
                    low=Decimal(close),
                    close=Decimal(close),
                    volume=Decimal("10"),
                    confirm=True,
                    source=candle_source,
                )
                for open_time, close in zip(opens, closes, strict=True)
            ]
        )
    strategy = make_strategy(
        name="BTC/ETH 相对价值",
        category="relative_value",
        direction="long_short",
        rule=RULE,
        params=PAIR_PARAMS,
        inst_ids=INSTRUMENTS,
    )

    response = client.post(
        "/api/backtests",
        json=payload(
            strategy.current_version_id,
            data_source="okx",
            targets={"mode": "single", "inst_ids": ["ETH-USDT"]},
        ),
    )

    assert response.status_code == 400, response.text
    detail = response.json()["detail"]
    assert "旧来源" in detail
    assert "okx_spot" in detail
    assert "请把数据源改成 okx_spot" in detail
    assert "缺 0 根" not in detail, "不能一边说「没有缺口」一边拒绝"
    assert "candle-backfills" not in detail, "回填不会写 okx，给出的下一步必须有效"


def test_replay_cumulative_pnl_is_the_equity_minus_the_initial_capital(
    client: TestClient, version_id: str
) -> None:
    """回放页下方那条曲线直接用后端算的累计收益：与「净值 − 初始资金」逐点相等。

    页面不做这个减法（前端不做派生计算），因此这条等式必须由接口自己满足。
    """

    summary = run_single(client, version_id)
    detail = client.get(f"/api/backtests/{summary['run_id']}").json()
    replay = client.get(f"/api/backtests/{summary['run_id']}/replay").json()

    initial = Decimal(detail["run"]["metrics"]["initial_capital"])
    expected = [Decimal(item["equity"]) - initial for item in replay["points"]]
    assert [Decimal(item["cumulative_pnl"]) for item in replay["points"]] == expected
    assert Decimal(replay["points"][0]["cumulative_pnl"]) == Decimal(0)


def test_replay_trade_events_carry_the_fill_amount(client: TestClient, version_id: str) -> None:
    """买卖表的「金额」列来自接口：等于该笔成交的价格 × 数量，前端不做乘法。"""

    summary = run_single(client, version_id)
    replay = client.get(f"/api/backtests/{summary['run_id']}/replay").json()

    assert replay["trades"]
    for item in replay["trades"]:
        assert Decimal(item["amount"]) == Decimal(item["price"]) * Decimal(item["qty"])


def test_conditions_drive_the_trades(client: TestClient) -> None:
    """AC1：同一标的、区间与周期，只有条件不同的两个版本，成交与净值曲线不同。"""

    start = seed_wave_market(("BTC-USDT",), count=120)
    window = {"start_date": start, "end_date": "2026-11-10"}
    narrow = make_strategy(
        name="上穿 103",
        direction="long_only",
        rule=threshold_rule(103, 103),
        inst_ids=["BTC-USDT"],
    )
    wide = make_strategy(
        name="上穿 105",
        direction="long_only",
        rule=threshold_rule(105, 105),
        inst_ids=["BTC-USDT"],
    )

    first = run_single(client, narrow.current_version_id, **window)
    second = run_single(client, wide.current_version_id, **window)
    assert first["run_id"] != second["run_id"]

    left = trade_timeline(client, first["run_id"])
    right = trade_timeline(client, second["run_id"])
    assert left and right
    assert left != right
    assert sum(1 for a, b in zip_longest(left, right) if a != b) >= 5

    left_curve = client.get(f"/api/backtests/{first['run_id']}").json()["equity_curve"]
    right_curve = client.get(f"/api/backtests/{second['run_id']}").json()["equity_curve"]
    assert [point["equity"] for point in left_curve] != [point["equity"] for point in right_curve]


def test_changing_an_indicator_parameter_moves_the_trades(client: TestClient) -> None:
    """AC3：同一策略只把肯特纳通道倍数从 2.25 改成 3.25，成交笔数与净值曲线变化。"""

    start = seed_wave_market(("BTC-USDT",), count=120, period=6.0, amplitude=5.0, noise=0.8)
    window = {"start_date": start, "end_date": "2026-11-10"}
    narrow = make_strategy(
        name="通道 2.25",
        direction="long_only",
        rule=keltner_rule(2.25),
        inst_ids=["BTC-USDT"],
    )
    wide = make_strategy(
        name="通道 3.25",
        direction="long_only",
        rule=keltner_rule(3.25),
        inst_ids=["BTC-USDT"],
    )

    first = run_single(client, narrow.current_version_id, **window)
    second = run_single(client, wide.current_version_id, **window)

    left = trade_timeline(client, first["run_id"])
    right = trade_timeline(client, second["run_id"])
    assert left and right
    assert left != right
    assert first["metrics"]["trade_count"] != second["metrics"]["trade_count"]

    left_curve = client.get(f"/api/backtests/{first['run_id']}").json()["equity_curve"]
    right_curve = client.get(f"/api/backtests/{second['run_id']}").json()["equity_curve"]
    assert [point["equity"] for point in left_curve] != [point["equity"] for point in right_curve]


def test_fifteen_minute_three_instrument_keltner_adx_scenario(client: TestClient) -> None:
    """AC5：`15m` + 三个标的 + `KC 2.25 / KC 3.25 / ADX >= 30` 跑通并读到交易。

    进场：收盘价上穿肯特纳通道上轨（倍数 2.25）且 ADX 不低于 30；
    出场：收盘价下穿肯特纳通道上轨（倍数 3.25）。
    """

    inst_ids = ["BTC-USDT", "ETH-USDT", "SOL-USDT"]
    start = seed_wave_market(inst_ids, count=384, bar="15m", period=12.0, amplitude=4.0)
    rule = {
        "entry": {
            "logic": "and",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_above",
                    "right": {"indicator": "keltner", "output": "upper", "mult": 2.25},
                },
                {
                    "left": {"indicator": "adx", "output": "adx"},
                    "op": "gte",
                    "right": {"value": 30},
                },
            ],
        },
        "exit": {
            "logic": "or",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_below",
                    "right": {"indicator": "keltner", "output": "upper", "mult": 3.25},
                }
            ],
        },
    }
    strategy = make_strategy(
        name="15m 肯特纳 + ADX",
        bar="15m",
        direction="long_only",
        rule=rule,
        inst_ids=inst_ids,
    )

    created = client.post(
        "/api/backtests",
        json=payload(
            strategy.current_version_id,
            bar="15m",
            start_date=start,
            end_date="2026-11-10",
            targets={"mode": "list", "inst_ids": inst_ids},
        ),
    )
    assert created.status_code == 202, created.text
    batch = created.json()
    assert batch["status"] == "succeeded"
    assert len(batch["run_ids"]) == 3

    trades = 0
    for run_id in batch["run_ids"]:
        detail = client.get(f"/api/backtests/{run_id}").json()
        trades += len(detail["trades"])
    assert trades > 0, "该场景必须真的产生成交，否则验不出条件已接入"
