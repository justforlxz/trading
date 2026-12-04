"""逐根生成：落库形状、`last_price` 校验、缓存不调模型、断点续跑、失败降级与顺序性。

用例都走真实数据库（标的 + K 线经业务写入路径落库），模型调用用注入的假端点替代：
这样才能断言「调用了几次」与「哪一根失败了」，同时不联网。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select

from app.agent import (
    AgentChatError,
    AgentDecisionRow,
    GenerationPlan,
    InstrumentOutcome,
    plan_generation,
    run_instrument,
    save_agent_config,
)
from app.core import Bar, NotFound, Timeframe, ValidationError
from app.db import session_scope
from app.instrument import sync_instruments
from app.market import upsert_candles
from tests.factories.instruments import make_ref

INST_ID = "XAAPL-USDT"
DAY = timedelta(days=1)
START = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
BARS = 5


def _seed(instrument_id: str = INST_ID, *, bars: int = BARS) -> None:
    """登记标的并写入 ``bars`` 根日线；收盘价固定 100，便于对价位做断言。"""

    sync_instruments([make_ref(inst_id=instrument_id)])
    upsert_candles(
        [
            Bar(
                inst_id=instrument_id,
                timeframe=Timeframe.parse("1d"),
                open_time=START + DAY * index,
                open=Decimal(100),
                high=Decimal(101),
                low=Decimal(99),
                close=Decimal(100),
                volume=Decimal(10),
                confirm=True,
                source="okx_spot",
            )
            for index in range(bars)
        ]
    )


def _plan(**overrides: Any) -> GenerationPlan:
    """按默认 5 根区间建计划；需要改标的或批次时用 ``overrides``。"""

    options: dict[str, Any] = {
        "inst_ids": [INST_ID],
        "bar": "1d",
        "start_date": START.date(),
        "end_date": (START + DAY * (BARS - 1)).date(),
        "template_id": "t1",
        "run_key": "batch-a",
    }
    options.update(overrides)
    return plan_generation(**options)


def _decision(
    action: str = "buy",
    weight: str = "0.5",
    *,
    target: str | None = None,
    stop: str | None = None,
    confidence: str | None = "0.6",
) -> str:
    """构造一段契约形状的模型回复。"""

    payload: dict[str, Any] = {"action": action, "weight": weight, "reason": "测试用"}
    if target is not None:
        payload["target_price"] = target
    if stop is not None:
        payload["stop_price"] = stop
    if confidence is not None:
        payload["confidence"] = confidence
    return json.dumps(payload)


class FakeChat:
    """按顺序返回预设回复的假端点；可指定第几次调用失败。"""

    def __init__(
        self,
        responses: Sequence[str] | None = None,
        *,
        fail_at: int | None = None,
        error: AgentChatError | None = None,
    ) -> None:
        self._responses = list(responses or [])
        self._fail_at = fail_at
        self._error = error or AgentChatError("上游返回 500，已尝试 3 次")
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, messages: Sequence[Any]) -> str:
        self.calls.append([dict(message) for message in messages])
        if self._fail_at is not None and len(self.calls) == self._fail_at:
            raise self._error
        if not self._responses:
            return _decision()
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        return self._responses[index]

    @property
    def user_prompts(self) -> list[str]:
        return [item[-1]["content"] for item in self.calls]


@pytest.fixture(autouse=True)
def _agent_model() -> None:
    """生成需要知道模型名（决策行要记录它）；只改设置文档，不联网。"""

    save_agent_config(model="group/flash")


def _rows(run_key: str) -> list[AgentDecisionRow]:
    with session_scope() as session:
        return list(
            session.scalars(
                select(AgentDecisionRow)
                .where(AgentDecisionRow.run_key == run_key)
                .order_by(AgentDecisionRow.as_of)
            )
        )


def test_run_writes_one_row_per_bar_with_template_version_and_model() -> None:
    _seed()
    plan = _plan()
    chat = FakeChat([_decision()])

    outcome = run_instrument(plan.items[0], plan, chat=chat)

    rows = _rows(plan.items[0].run_key)
    assert len(rows) == BARS
    assert outcome.generated == BARS
    assert outcome.model_calls == BARS
    assert outcome.failed == 0
    assert outcome.missing == 0
    assert {row.template_id for row in rows} == {"t1"}
    assert {row.template_version for row in rows} == {1}
    assert {row.model for row in rows} == {"group/flash"}
    assert {row.action for row in rows} == {"buy"}
    assert rows[0].as_of == START
    assert rows[-1].as_of == START + DAY * (BARS - 1)


def test_validation_receives_the_current_price() -> None:
    """目标价落在进场价下方时，只有拿到当前价才会判矛盾并丢弃两个价位。"""

    _seed()
    plan = _plan()
    # buy 的目标价 90 低于当前价 100：只比 target > stop 会通过，比当前价才判 invalid_levels。
    chat = FakeChat([_decision(target="90", stop="80")])

    run_instrument(plan.items[0], plan, chat=chat)

    row = _rows(plan.items[0].run_key)[0]
    assert "invalid_levels" in row.warnings
    assert row.target_price is None
    assert row.stop_price is None
    # 价位被丢弃不影响仓位决策：action 仍然是 buy。
    assert row.action == "buy"


def test_missing_confidence_stays_null() -> None:
    """模型不给置信度时落 NULL，不许拿 0 冒充。"""

    _seed()
    plan = _plan()
    chat = FakeChat([_decision(action="hold", weight="0", confidence=None)])

    run_instrument(plan.items[0], plan, chat=chat)

    row = _rows(plan.items[0].run_key)[0]
    assert row.confidence is None
    assert "missing_confidence" in row.warnings


def test_second_batch_reuses_cache_without_calling_the_model() -> None:
    """换一个批次标识重跑同一份行情：0 次模型调用，落库内容逐项一致。"""

    _seed()
    first = _plan(run_key="batch-1")
    chat = FakeChat([_decision(confidence="0.62")])
    first_outcome = run_instrument(first.items[0], first, chat=chat)
    assert first_outcome.model_calls == BARS

    second = _plan(run_key="batch-2")
    second_outcome = run_instrument(second.items[0], second, chat=chat)

    assert len(chat.calls) == BARS  # 没有新增调用
    assert second_outcome.model_calls == 0
    assert second_outcome.cached == BARS
    first_rows = _rows(first.items[0].run_key)
    second_rows = _rows(second.items[0].run_key)
    assert len(second_rows) == BARS
    assert [
        (row.prompt_hash, row.action, row.weight, row.confidence, row.response_raw)
        for row in first_rows
    ] == [
        (row.prompt_hash, row.action, row.weight, row.confidence, row.response_raw)
        for row in second_rows
    ]


def test_resume_skips_rows_that_already_exist() -> None:
    """中断后重提同一批次：已生成的前缀不重跑，只补剩下的根。"""

    _seed()
    plan = _plan(run_key="batch-resume")
    # 模拟「跑到第 2 根就中断」：先只生成前 2 根。
    partial = replace(plan, items=(replace(plan.items[0], bars=plan.items[0].bars[:2]),))
    chat = FakeChat([_decision()])
    run_instrument(partial.items[0], partial, chat=chat)
    assert len(chat.calls) == 2

    outcome = run_instrument(plan.items[0], plan, chat=chat)

    assert len(chat.calls) == BARS  # 只补了后 3 根
    assert outcome.skipped == 2
    assert outcome.model_calls == BARS - 2
    assert len(_rows(plan.items[0].run_key)) == BARS


def test_chat_failure_is_recorded_as_hold_and_the_run_continues() -> None:
    """注入一次上游 500：该根记 failed + hold，其余根继续，统计里缺 1 根。"""

    _seed()
    plan = _plan(run_key="batch-failed")
    chat = FakeChat([_decision()], fail_at=3)

    outcome = run_instrument(plan.items[0], plan, chat=chat)

    rows = _rows(plan.items[0].run_key)
    failed = [row for row in rows if row.response_status == "failed"]
    assert len(rows) == BARS
    assert len(failed) == 1
    assert failed[0].action == "hold"
    assert failed[0].weight == Decimal(0)
    assert failed[0].response_raw is None
    assert failed[0].warnings.startswith('["chat_error: ')
    assert outcome.failed == 1
    assert outcome.missing == 1
    assert outcome.model_calls == BARS


def test_timeout_gets_its_own_status() -> None:
    """超时与其它失败分开记：`response_status=timeout`。"""

    _seed()
    plan = _plan(run_key="batch-timeout")
    chat = FakeChat(
        [_decision()],
        fail_at=2,
        error=AgentChatError("请求超时（60 秒）", kind="timeout"),
    )

    outcome = run_instrument(plan.items[0], plan, chat=chat)

    assert outcome.failed == 1
    statuses = [row.response_status for row in _rows(plan.items[0].run_key)]
    assert statuses[1] == "timeout"


def test_later_prompts_include_earlier_decisions() -> None:
    """第 2 根的提示词里能看到第 1 根决策累积出的持仓——顺序性可验证。"""

    _seed(bars=2)
    plan = _plan(end_date=(START + DAY).date())
    chat = FakeChat([_decision(action="buy", weight="0.5"), _decision(action="hold", weight="0")])

    run_instrument(plan.items[0], plan, chat=chat)

    first_prompt, second_prompt = chat.user_prompts
    assert "当前持仓：flat" in first_prompt
    assert "当前持仓：long" in second_prompt
    assert first_prompt != second_prompt


def test_plan_rejects_a_batch_over_the_limit() -> None:
    """2000 根的请求在前置校验就拒绝，并说清上限数值。"""

    _seed()
    with pytest.raises(ValidationError) as caught:
        plan_generation(
            inst_ids=[INST_ID],
            bar="1m",
            # 两天一分钟线 = 2,880 根，远超默认上限；用 1m 是因为日线的「应有根数」
            # 要查休市日表，而表里只编到 2027 年，凑不出 2,000 个交易日。
            start_date=datetime(2026, 7, 1, tzinfo=UTC).date(),
            end_date=datetime(2026, 7, 2, tzinfo=UTC).date(),
            template_id="t1",
        )

    message = str(caught.value)
    assert "500" in message
    assert "单批次上限" in message


def test_plan_rejects_an_unknown_instrument() -> None:
    with pytest.raises(ValidationError, match="未找到标的"):
        plan_generation(
            inst_ids=["NOPE-USDT"],
            bar="1d",
            start_date=START.date(),
            end_date=(START + DAY).date(),
            template_id="t1",
        )


def test_plan_rejects_a_window_without_candles() -> None:
    _seed()
    with pytest.raises(ValidationError, match="没有已收盘"):
        plan_generation(
            inst_ids=[INST_ID],
            bar="1d",
            start_date=datetime(2026, 12, 1, tzinfo=UTC).date(),
            end_date=datetime(2026, 12, 5, tzinfo=UTC).date(),
            template_id="t1",
        )


def test_plan_rejects_a_missing_template() -> None:
    _seed()
    with pytest.raises(NotFound, match="未找到提示词模板"):
        plan_generation(
            inst_ids=[INST_ID],
            bar="1d",
            start_date=START.date(),
            end_date=(START + DAY * (BARS - 1)).date(),
            template_id="nope",
        )


def test_plan_requires_a_configured_model() -> None:
    _seed()
    save_agent_config(model="")
    with pytest.raises(ValidationError, match="模型名还没配置"):
        _plan()


def test_outcome_reports_per_instrument_counts() -> None:
    """`InstrumentOutcome` 的计数逐项对得上落库行，装配层才能据此报进度。"""

    _seed()
    plan = _plan()
    chat = FakeChat([_decision()])

    outcome = run_instrument(plan.items[0], plan, chat=chat)

    assert isinstance(outcome, InstrumentOutcome)
    assert outcome.inst_id == INST_ID
    assert outcome.total_bars == BARS
    assert outcome.generated == BARS
    assert outcome.skipped == 0
    assert outcome.cached == 0
