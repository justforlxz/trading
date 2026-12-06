"""agent 回测入口：策略类别 `agent`、决策驱动、逐根止盈止损与缺失标注。

用例全部走真实数据库：标的走同步路径、日线走落库路径、决策走 `save_decision`、回测走
`POST /api/backtests` 与既有的结果落库，与生产是同一条链路。成本全部配成 0，成交价因此
就是执行参考价本身，可以直接与决策里的目标价对照。
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.agent import AgentDecision, AgentTemplate, save_decision
from app.core import Bar, Timeframe, ValidationError
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.strategy import create_strategy
from tests.factories.instruments import make_ref
from tests.factories.strategies import make_strategy

INST_ID = "XBTC-USDT"
PRODUCT_KEY = "BTC"
SOURCE = "okx_spot"
DAY = timedelta(days=1)
FIRST = datetime(2026, 11, 5, tzinfo=UTC)
TEMPLATE = AgentTemplate(id="t1", name="默认", version=1, system="s", user="u")
#: 六根日线的开高低收：留出上影线，让挂在 104 的止盈能在第 4 根被触发。
OHLC: tuple[tuple[str, str, str, str], ...] = (
    ("100", "102", "99", "101"),
    ("101", "103", "100", "102"),
    ("102", "104", "101", "103"),
    ("103", "105", "102", "104"),
    ("104", "106", "103", "105"),
    ("105", "107", "104", "106"),
)
WINDOW = {"start_date": "2026-11-05", "end_date": "2026-11-10"}
#: 相对价值模板的参数：条件规则回测的对照用例用，与主用例共用同一份行情。
PAIR_PARAMS = {"reversion_window": 3, "strength_window": 2, "pair_count": 1}


def seed_market() -> None:
    """标的走同步路径、日线走落库路径，形状与生产写入一致。"""

    sync_instruments([make_ref(inst_id=INST_ID, base_ccy="BTC", inst_category="1")])
    upsert_candles(
        [
            Bar(
                inst_id=INST_ID,
                timeframe=Timeframe.parse("1d"),
                open_time=FIRST + DAY * index,
                open=Decimal(open_),
                high=Decimal(high),
                low=Decimal(low),
                close=Decimal(close),
                volume=Decimal("10"),
                confirm=True,
                source=SOURCE,
            )
            for index, (open_, high, low, close) in enumerate(OHLC)
        ]
    )


def put_decisions(run_key: str, rows: Sequence[dict[str, object]]) -> None:
    """按逐根生成的口径落库：`run_key` 写成 `批次:标的`。"""

    for index, row in enumerate(rows):
        moment = FIRST + DAY * index
        save_decision(
            run_key=f"{run_key}:{INST_ID}",
            inst_id=INST_ID,
            bar="1d",
            as_of=moment,
            template=TEMPLATE,
            model="group/flash",
            prompt_hash=f"hash-{run_key}-{index}",
            decision=AgentDecision(
                action=str(row.get("action", "hold")),
                weight=Decimal(str(row.get("weight", "0"))),
                target_price=(
                    None if row.get("target_price") is None else Decimal(str(row["target_price"]))
                ),
                stop_price=(
                    None if row.get("stop_price") is None else Decimal(str(row["stop_price"]))
                ),
                confidence=None,
                reason="测试决策",
                response_status=str(row.get("response_status", "ok")),
                warnings=()
                if row.get("response_status", "ok") == "ok"
                else ("chat_error: 模拟失败",),
                raw='{"action":"hold"}',
            ),
            latency_ms=10,
            now=moment,
        )


def agent_version(*, run_key: str, max_weight: str = "1", direction: str = "long_short") -> str:
    """建一个 agent 类别的策略版本：`rule_json` 留空，参数记住批次与权重上限。"""

    record = create_strategy(
        name=f"Agent 回测 {run_key}",
        category="agent",
        description=None,
        timeframe="1d",
        direction=direction,
        rule_json={},
        parameters={"model": "group/flash", "run_key": run_key, "max_weight": max_weight},
        instrument_ids=[INST_ID],
        cost_model=None,
        position_sizing=None,
        change_note="agent 首版",
    )
    return record.current_version_id


def payload(version_id: str) -> dict[str, object]:
    """一份可以原样重放的请求；成本全为 0，成交价即执行参考价。"""

    return {
        "strategy_version_id": version_id,
        "targets": {"mode": "single", "inst_ids": [INST_ID], "group": None},
        "bar": "1d",
        **WINDOW,
        "initial_capital": "10000",
        "quote_currency": "USDT",
        "position_size": "10000",
        "max_position_pct": "1",
        "costs": {
            "maker_fee_bps": "0",
            "taker_fee_bps": "0",
            "slippage_bps": "0",
            "spread_bps": "0",
        },
        "funding_enabled": False,
        "execution_model": "next_open",
        "data_source": SOURCE,
    }


def run_agent(client: TestClient, version_id: str) -> dict[str, object]:
    created = client.post("/api/backtests", json=payload(version_id))
    assert created.status_code == 202, created.text
    return created.json()


def detail(client: TestClient, run_id: str) -> dict[str, object]:
    response = client.get(f"/api/backtests/{run_id}")
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture()
def market() -> None:
    seed_market()


def test_agent_backtest_trades_the_persisted_decisions(client: TestClient, market: None) -> None:
    """买在决策下一根的开盘、卖在卖决策下一根的开盘，成交价与行情逐字段对上。"""

    put_decisions(
        "agent-trend",
        [
            {"action": "hold"},
            {"action": "buy", "weight": "0.5"},
            {"action": "hold"},
            {"action": "hold"},
            {"action": "sell", "weight": "0.5"},
            {"action": "hold"},
        ],
    )
    summary = run_agent(client, agent_version(run_key="agent-trend"))

    assert summary["status"] == "succeeded"
    assert summary["strategy_version_id"] is not None
    assert summary["metrics"]["trade_count"] >= 1
    # agent 参数原样写进运行身份，列表页据此区分不同批次。
    assert summary["params"]["run_key"] == "agent-trend"
    body = detail(client, str(summary["run_id"]))
    trade = body["trades"][0]
    assert trade["side"] == "long"
    assert trade["entry_price"] == "102"  # 买决策那根的下一根开盘价
    assert trade["exit_price"] == "105"  # 卖决策那根的下一根开盘价
    assert Decimal(trade["pnl"]) > 0

    # 回放页读的就是这两个接口：K 线、买卖标记、净值与成交事件都要能取到。
    replay = client.get(f"/api/backtests/{summary['run_id']}/replay")
    assert replay.status_code == 200, replay.text
    replay_body = replay.json()
    assert len(replay_body["points"]) == len(OHLC)
    assert len(replay_body["trades"]) == 2 * int(summary["metrics"]["trade_count"])
    chart = client.get(f"/api/backtests/{summary['run_id']}/chart")
    assert chart.status_code == 200, chart.text
    chart_body = chart.json()
    assert len(chart_body["candles"]) == len(OHLC)
    assert len(chart_body["markers"]) == 2 * int(summary["metrics"]["trade_count"])


def test_all_hold_decisions_produce_no_trades(client: TestClient, market: None) -> None:
    """同一段行情换一组全 `hold` 的决策：一笔都不成交，且不是上一次运行的复用。"""

    put_decisions(
        "agent-trend",
        [
            {"action": "hold"},
            {"action": "buy", "weight": "0.5"},
            {"action": "hold"},
            {"action": "hold"},
            {"action": "sell", "weight": "0.5"},
            {"action": "hold"},
        ],
    )
    put_decisions("agent-hold", [{"action": "hold"} for _ in OHLC])

    trading = run_agent(client, agent_version(run_key="agent-trend"))
    holding = run_agent(client, agent_version(run_key="agent-hold"))

    assert trading["metrics"]["trade_count"] >= 1
    assert holding["metrics"]["trade_count"] == 0
    assert holding["run_id"] != trading["run_id"]


def test_take_profit_levels_become_the_exit_price(client: TestClient, market: None) -> None:
    """决策里的 `target_price` 直接变成这一笔的出场价，原因记 `take_profit`。"""

    put_decisions(
        "agent-tp",
        [
            {"action": "hold"},
            {"action": "buy", "weight": "0.5", "target_price": "104", "stop_price": "95"},
            {"action": "hold"},
            {"action": "hold"},
            {"action": "hold"},
            {"action": "hold"},
        ],
    )
    summary = run_agent(client, agent_version(run_key="agent-tp"))
    body = detail(client, str(summary["run_id"]))

    trade = body["trades"][0]
    assert trade["reason"] == "take_profit"
    assert trade["exit_price"] == "104"
    # 建仓价是买入决策下一根的开盘价：102；止盈价来自决策里的 target_price。
    assert trade["entry_price"] == "102"
    assert Decimal(trade["pnl"]) > 0


def test_missing_decisions_are_counted_and_do_not_stop_the_run(
    client: TestClient, market: None
) -> None:
    """一根失败决策：整次回测照常跑完，缺失根数在结果里能看到（这里是 1 根）。"""

    put_decisions(
        "agent-missing",
        [
            {"action": "hold"},
            {"action": "buy", "weight": "0.5"},
            {"action": "hold", "response_status": "failed"},
            {"action": "hold"},
            {"action": "sell", "weight": "0.5"},
            {"action": "hold"},
        ],
    )
    summary = run_agent(client, agent_version(run_key="agent-missing"))

    assert summary["status"] == "succeeded"
    assert summary["agent_missing_bars"] == 1
    assert summary["metrics"]["trade_count"] >= 1
    body = detail(client, str(summary["run_id"]))
    assert body["run"]["agent_missing_bars"] == 1


def test_condition_rule_runs_have_no_agent_missing_count(client: TestClient, market: None) -> None:
    """条件规则回测不读决策：该字段为 null，不被读成「缺失 0 根」。"""

    rule = {
        "entry": {
            "logic": "and",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_above",
                    "right": {"value": 102},
                }
            ],
        },
        "exit": {
            "logic": "or",
            "conditions": [
                {
                    "left": {"indicator": "close", "output": "close"},
                    "op": "cross_below",
                    "right": {"value": 102},
                }
            ],
        },
    }
    version = make_strategy(
        name="条件规则回测",
        category="relative_value",
        direction="long_short",
        rule=rule,
        params=PAIR_PARAMS,
        inst_ids=[INST_ID],
    )
    summary = run_agent(client, version.current_version_id)

    assert summary["status"] == "succeeded"
    assert summary["agent_missing_bars"] is None


def test_an_agent_strategy_with_a_condition_rule_is_refused(market: None) -> None:
    """`rule_json` 对 agent 类别不参与计算：写了进场/出场条件直接拒绝，而不是静默忽略。"""

    with pytest.raises(ValidationError, match="rule_json 请留空"):
        create_strategy(
            name="带条件的 agent 策略",
            category="agent",
            description=None,
            timeframe="1d",
            direction="long_short",
            rule_json={
                "entry": {"logic": "and", "conditions": []},
                "exit": {"logic": "or", "conditions": []},
            },
            parameters=None,
            instrument_ids=[INST_ID],
            cost_model=None,
            position_sizing=None,
            change_note="非法组合",
        )


def trades_by_side(client: TestClient, run_id: str) -> dict[str, int]:
    """按持仓方向统计成交笔数；每个方向直接读接口的 `total`，不受分页上限影响。"""

    counts: dict[str, int] = {}
    for side in ("long", "short"):
        response = client.get(
            f"/api/backtests/{run_id}/trades",
            params={"view": "trade", "side": side, "limit": 1},
        )
        assert response.status_code == 200, response.text
        counts[side] = int(response.json()["total"])
    return counts


def entries(client: TestClient, run_id: str, side: str) -> set[str]:
    """某个方向的开仓时刻集合。

    真实数据上多头成交行数会随权益路径变化（反向成交的分笔尾差），开仓次数不会；断言
    开仓次数才不会给出比真实行为更强的保证。用例数据小于一页，超过时直接报错而不是
    静默少算。
    """

    response = client.get(
        f"/api/backtests/{run_id}/trades", params={"view": "trade", "side": side, "limit": 200}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert int(body["total"]) <= 200, "用例成交数超过一页，需要改成翻页统计"
    return {str(trade["entry_time"]) for trade in body["items"]}


#: 多空交替的一批决策：`long_short` 下会跑出平掉的多单与空单，两种方向都有成交。
SIDES_DECISIONS: tuple[dict[str, object], ...] = (
    {"action": "hold"},
    {"action": "buy", "weight": "0.5"},
    {"action": "sell", "weight": "0.5"},
    {"action": "buy", "weight": "0.5"},
    {"action": "sell", "weight": "0.5"},
    {"action": "hold"},
)


def test_long_only_drops_short_legs_without_touching_long_ones(
    client: TestClient, market: None
) -> None:
    """`long_only` 只留多头腿：空单归零，多头开仓次数与 `long_short` 相同。"""

    put_decisions("agent-sides", SIDES_DECISIONS)
    both_run = run_agent(client, agent_version(run_key="agent-sides", direction="long_short"))
    only_run = run_agent(client, agent_version(run_key="agent-sides", direction="long_only"))

    both = trades_by_side(client, str(both_run["run_id"]))
    only = trades_by_side(client, str(only_run["run_id"]))
    both_run_id = str(both_run["run_id"])
    only_run_id = str(only_run["run_id"])

    assert both["long"] > 0
    assert both["short"] > 0
    assert only["short"] == 0
    assert entries(client, only_run_id, "long") == entries(client, both_run_id, "long")


def test_short_only_drops_long_legs_without_touching_short_ones(
    client: TestClient, market: None
) -> None:
    """`short_only` 只留空头腿：多单归零，空头开仓次数与 `long_short` 相同。"""

    put_decisions("agent-sides-short", SIDES_DECISIONS)
    both_run = run_agent(client, agent_version(run_key="agent-sides-short", direction="long_short"))
    only_run = run_agent(client, agent_version(run_key="agent-sides-short", direction="short_only"))

    both = trades_by_side(client, str(both_run["run_id"]))
    only = trades_by_side(client, str(only_run["run_id"]))
    both_run_id = str(both_run["run_id"])
    only_run_id = str(only_run["run_id"])

    assert both["long"] > 0
    assert both["short"] > 0
    assert only["long"] == 0
    assert entries(client, only_run_id, "short") == entries(client, both_run_id, "short")


def test_an_opposite_decision_does_not_lend_its_exit_levels_to_the_held_leg(
    client: TestClient, market: None
) -> None:
    """`long_only` 下空头决策的止盈止损不能套到多头腿上。

    卖决策给的是空头的止盈价（在入场价下方）：多头持有到卖决策生效那一根时，若把这条
    价位当止盈用，就会在 103 成交，而正确行为是按目标组合在开盘价 104 平掉。
    """

    put_decisions(
        "agent-levels",
        [
            {"action": "hold"},
            {"action": "buy", "weight": "0.5"},
            {"action": "hold"},
            {"action": "sell", "weight": "0.5", "target_price": "103"},
            {"action": "hold"},
            {"action": "hold"},
        ],
    )
    summary = run_agent(client, agent_version(run_key="agent-levels", direction="long_only"))
    trade = detail(client, str(summary["run_id"]))["trades"][0]

    assert trade["reason"] != "take_profit"
    assert trade["exit_price"] == "104"  # 卖决策下一根的开盘价
