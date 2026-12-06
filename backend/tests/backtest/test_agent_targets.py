"""决策 → 回测输入：动作映射、逐 bar 价位、缺失根数与决策集指纹。

用例都走真实数据库（标的走同步路径、决策走 `save_decision`），因此筛选、同一时点取最新
一条、`run_key` 的两种写法这些读路径规则是被真正执行过的，不是照着 SQL 的想象写断言。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.agent import (
    AgentDecision,
    AgentTemplate,
    save_decision,
)
from app.backtest import agent_run_inputs
from app.core import ValidationError
from app.instrument import sync_instruments
from tests.factories.instruments import make_ref

INST_ID = "XBTC-USDT"
DAY = timedelta(days=1)
START = datetime(2026, 7, 1, tzinfo=UTC)
BARS = 6
TEMPLATE = AgentTemplate(id="t1", name="默认", version=1, system="s", user="u")


def timeline(count: int = BARS) -> list[datetime]:
    return [START + DAY * index for index in range(count)]


def decision_row(
    *,
    action: str = "hold",
    weight: str = "0",
    target_price: str | None = None,
    stop_price: str | None = None,
    response_status: str = "ok",
    reason: str = "测试",
) -> AgentDecision:
    return AgentDecision(
        action=action,
        weight=Decimal(weight),
        target_price=None if target_price is None else Decimal(target_price),
        stop_price=None if stop_price is None else Decimal(stop_price),
        confidence=None,
        reason=reason,
        response_status=response_status,
        warnings=() if response_status == "ok" else ("chat_error: 模拟失败",),
        raw='{"action":"hold"}',
    )


def put(
    index: int,
    *,
    run_key: str = "batch-1",
    model: str = "group/flash",
    prompt_hash: str = "hash-a",
    created: datetime | None = None,
    **decision: object,
) -> None:
    """把一条决策写到「批次:标的」这一行上，形状与逐根生成一致。"""

    save_decision(
        run_key=f"{run_key}:{INST_ID}",
        inst_id=INST_ID,
        bar="1d",
        as_of=START + DAY * index,
        template=TEMPLATE,
        model=model,
        prompt_hash=prompt_hash,
        decision=decision_row(**decision),  # type: ignore[arg-type]
        latency_ms=10,
        now=START + DAY * index if created is None else created,
    )


@pytest.fixture()
def instrument() -> None:
    sync_instruments([make_ref(inst_id=INST_ID, base_ccy="BTC", inst_category="1")])


def inputs(
    *,
    parameters: dict[str, object] | None = None,
    weight_cap: str = "1",
    count: int = BARS,
    direction: str = "long_short",
):
    return agent_run_inputs(
        inst_id=INST_ID,
        product_key="BTC",
        bar="1d",
        direction=direction,
        parameters={"run_key": "batch-1"} if parameters is None else parameters,
        timeline=timeline(count),
        weight_cap=Decimal(weight_cap),
    )


def test_buy_and_sell_become_one_leg_with_the_declared_side(instrument: None) -> None:
    """`buy` → 多头腿、`sell` → 空头腿；权重原样，方向只由动作决定。"""

    put(0, action="buy", weight="0.25")
    put(2, action="sell", weight="0.4")

    result = inputs()

    assert [(target.as_of, [leg.side for leg in target.legs]) for target in result.targets] == [
        (START, ["long"]),
        (START + DAY * 2, ["short"]),
    ]
    assert [leg.target_weight for target in result.targets for leg in target.legs] == [
        Decimal("0.25"),
        Decimal("0.4"),
    ]
    assert [leg.product_key for target in result.targets for leg in target.legs] == ["BTC", "BTC"]


def test_hold_does_not_emit_a_target_so_the_position_is_kept(instrument: None) -> None:
    """`hold` 不给目标组合：引擎在那一根不调仓，等于维持既有持仓。

    若把它写成一条权重 0 的腿，引擎会在下一根平掉仓位——`hold` 行的权重只是模型对
    当前仓位的描述，不是平仓指令。
    """

    put(0, action="buy", weight="0.3")
    put(1, action="hold", weight="0.3")
    put(2, action="hold", weight="0.3")

    result = inputs()

    assert len(result.targets) == 1
    assert result.targets[0].as_of == START


def test_a_zero_weight_buy_flattens_the_leg(instrument: None) -> None:
    """`buy`/`sell` 权重为 0 等同于空仓：给出空腿组合，显式平掉。"""

    put(0, action="buy", weight="0.3", target_price="120", stop_price="90")
    put(1, action="buy", weight="0")

    result = inputs()

    assert [len(target.legs) for target in result.targets] == [1, 0]
    # 空仓之后不再挂价位：第三条决策前没有任何生效的止盈止损。
    assert result.exits[START + DAY * 2] == {}


def test_exit_levels_take_effect_on_the_next_bar(instrument: None) -> None:
    """价位按「决策那根 → 下一根生效」给，不会拿同一根的高低价判定（前视）。"""

    put(0, action="buy", weight="0.3", target_price="120", stop_price="95")

    result = inputs()

    assert result.exits[START] == {}
    leg_exit = result.exits[START + DAY]["BTC"]
    assert leg_exit.take_profit == Decimal("120")
    assert leg_exit.stop_loss == Decimal("95")


def test_hold_keeps_the_previous_levels_and_replaces_them_when_given(instrument: None) -> None:
    """`hold` 不动仓位，因此价位沿用上一份；自己给了价位就换成新的。"""

    put(0, action="buy", weight="0.3", target_price="120", stop_price="95")
    put(1, action="hold", weight="0.3")
    put(2, action="hold", weight="0.3", target_price="125", stop_price="100")

    result = inputs()

    assert result.exits[START + DAY]["BTC"].take_profit == Decimal("120")
    # 第 1 根的 hold 没给价位：第 2 根仍沿用建仓那份。
    assert result.exits[START + DAY * 2]["BTC"].take_profit == Decimal("120")
    # 第 2 根的 hold 给了价位：第 3 根换成新的。
    assert result.exits[START + DAY * 3]["BTC"].take_profit == Decimal("125")
    assert result.exits[START + DAY * 3]["BTC"].stop_loss == Decimal("100")


def test_a_new_entry_clears_the_previous_levels(instrument: None) -> None:
    """新的进场给的是这条腿完整的价位：留空即不设，不再沿用上一笔的。"""

    put(0, action="buy", weight="0.3", target_price="120", stop_price="95")
    put(1, action="sell", weight="0.2")

    result = inputs()

    assert result.exits[START + DAY * 2] == {}


def test_failed_decisions_are_held_and_counted_as_missing(instrument: None) -> None:
    """`response_status != ok` 按 `hold` 处理，并计入缺失根数；不中断其它决策。"""

    put(0, action="buy", weight="0.3")
    put(1, action="buy", weight="0.3", response_status="failed")
    put(2, action="sell", weight="0.2")

    result = inputs(count=3)

    assert result.missing_bars == 1
    # 失败的那一根没有产出目标组合；最后一条决策落在最后一根上，没有可成交的下一根，
    # 因此这里只有建仓那一条。
    assert [target.as_of for target in result.targets] == [START]


def test_bars_without_a_decision_count_as_missing(instrument: None) -> None:
    """没有落库决策的根同样按缺失计：未生成与生成失败都算。"""

    put(0, action="buy", weight="0.3")

    result = inputs(count=6)

    assert result.missing_bars == 5


def test_all_hold_decisions_produce_no_targets(instrument: None) -> None:
    """全部 `hold` 时没有任何目标组合，回测因此一笔都不会成交。"""

    for index in range(BARS):
        put(index, action="hold")

    result = inputs()

    assert result.targets == ()
    assert result.missing_bars == 0  # 都是有效决策，只是都在维持仓位


def test_the_weight_cap_is_the_tighter_of_the_two(instrument: None) -> None:
    """参数里的权重上限与请求给的取小：策略说最多能拿多少、用户说最多能拿多少。"""

    put(0, action="buy", weight="0.8")

    declared = inputs(parameters={"run_key": "batch-1", "max_weight": "0.3"})
    requested = inputs(parameters={"run_key": "batch-1", "max_weight": "0.9"}, weight_cap="0.5")

    assert declared.targets[0].legs[0].target_weight == Decimal("0.3")
    assert requested.targets[0].legs[0].target_weight == Decimal("0.5")


def test_the_batch_filter_accepts_both_run_key_spellings(instrument: None) -> None:
    """批次写批次名或 `批次:标的` 都认；不属于该批次的决策不参与。"""

    put(0, action="buy", weight="0.3", run_key="batch-1")
    put(1, action="sell", weight="0.2", run_key="batch-2")

    by_batch = inputs(parameters={"run_key": "batch-1"})
    by_full_key = inputs(parameters={"run_key": f"batch-1:{INST_ID}"})
    by_other = inputs(parameters={"run_key": "batch-2"})

    assert [target.as_of for target in by_batch.targets] == [START]
    assert [target.as_of for target in by_full_key.targets] == [START]
    assert [target.as_of for target in by_other.targets] == [START + DAY]


def test_the_model_filter_keeps_generations_apart(instrument: None) -> None:
    """不同模型的生成不能混成同一份决策集。"""

    put(0, action="buy", weight="0.3", model="group/flash")
    put(1, action="sell", weight="0.2", model="group/pro")

    result = inputs(parameters={"run_key": "batch-1", "model": "group/flash"})

    assert [target.as_of for target in result.targets] == [START]


def test_the_newest_row_wins_when_a_bar_was_generated_twice(instrument: None) -> None:
    """同一时点改了模板会重新生成一行：回测读到的是最新那一行。"""

    put(0, action="buy", weight="0.3", prompt_hash="hash-a")
    put(
        0,
        action="sell",
        weight="0.2",
        prompt_hash="hash-b",
        model="group/flash",
        created=START + timedelta(minutes=1),
    )

    result = inputs()

    assert result.targets[0].legs[0].side == "short"


def test_the_fingerprint_changes_when_a_decision_changes(instrument: None) -> None:
    """决策集指纹必须跟着决策走，否则换一份决策重跑会命中上一次运行的判重。"""

    put(0, action="buy", weight="0.3", run_key="batch-1")
    baseline = inputs(parameters={"run_key": "batch-1"}).fingerprint

    put(0, action="buy", weight="0.4", run_key="batch-2")
    changed = inputs(parameters={"run_key": "batch-2"}).fingerprint

    assert baseline != changed


def test_no_decisions_in_the_window_is_an_error(instrument: None) -> None:
    """窗口内一条决策都没有时明确报错，不给出一份「全缺失」的假回测。"""

    put(0, action="buy", weight="0.3")

    with pytest.raises(ValidationError, match="没有可回放的 agent 决策"):
        inputs(parameters={"run_key": "batch-9"})


def test_an_opposite_decision_does_not_replace_the_exit_levels(instrument: None) -> None:
    """方向不符的决策只丢掉腿，它按自己方向算的价位不能套到同向持仓上。

    空头的止损价在现价上方、止盈价在下方；借给多头就是「止损当止盈、止盈当止损」。
    """

    put(0, action="buy", weight="0.3", stop_price="80", target_price="120")
    put(1, action="sell", weight="0.3", stop_price="110", target_price="90")

    allowed = inputs(direction="long_short")
    filtered = inputs(direction="long_only")

    # 卖决策在第三根生效：long_short 下这条空头腿的价位随之生效。
    assert allowed.exits[timeline()[2]]["BTC"].stop_loss == Decimal("110")
    assert allowed.exits[timeline()[2]]["BTC"].take_profit == Decimal("90")
    # long_only 下这条腿会被 `_targets` 丢掉，仍持有的是买决策那条多头，价位保持不动。
    assert filtered.exits[timeline()[2]]["BTC"].stop_loss == Decimal("80")
    assert filtered.exits[timeline()[2]]["BTC"].take_profit == Decimal("120")
