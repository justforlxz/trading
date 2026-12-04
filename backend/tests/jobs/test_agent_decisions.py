"""生成队列：进度累计与「一个标的失败不拖垮整批」。

这里把 `run_instrument` 换掉，只验证装配层的计数与状态：真实逐根逻辑、缓存与失败降级
在 `tests/agent/test_generate.py`，接口路径在 `tests/api/test_agent_decisions.py`。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from app.agent import (
    DEFAULT_TEMPLATE,
    BarOutcome,
    GenerationPlan,
    GenerationPlanItem,
    InstrumentMeta,
    InstrumentOutcome,
    RiskConventions,
)
from app.core import Bar, Timeframe
from app.jobs import AgentDecisionQueue

START = datetime(2026, 7, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def _bars(inst_id: str, count: int = 4) -> tuple[Bar, ...]:
    """四根占位日线：队列只数根数，`run_instrument` 已被替换，不会读它们的内容。"""

    return tuple(
        Bar(
            inst_id=inst_id,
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
        for index in range(count)
    )


def _meta(inst_id: str) -> InstrumentMeta:
    return InstrumentMeta(
        inst_id=inst_id,
        display_symbol=inst_id,
        inst_type="SPOT",
        bar="1d",
        quote_ccy="USDT",
    )


def _plan(count: int = 2) -> GenerationPlan:
    """两个标的各四根的计划：`run_instrument` 被替换掉，只验证计数与状态。"""

    items = tuple(
        GenerationPlanItem(
            inst_id=f"INST-{index}",
            run_key=f"batch:INST-{index}",
            source="okx_spot",
            meta=_meta(f"INST-{index}"),
            bars=_bars(f"INST-{index}"),
        )
        for index in range(count)
    )
    return GenerationPlan(
        run_key="batch",
        bar="1d",
        start=START,
        end=START + DAY,
        template=DEFAULT_TEMPLATE,
        conventions=RiskConventions(),
        equity=Decimal("10000"),
        items=items,
    )


def _outcome(item: GenerationPlanItem, **counts: int) -> InstrumentOutcome:
    defaults = {
        "total_bars": 0,
        "generated": 0,
        "model_calls": 0,
        "cached": 0,
        "skipped": 0,
        "failed": 0,
        "missing": 0,
    }
    defaults.update(counts)
    return InstrumentOutcome(inst_id=item.inst_id, run_key=item.run_key, **defaults)


def test_progress_counts_follow_each_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    """逐根回调决定生成 / 失败 / 缺失与调用次数；进度就是这些计数的和。"""

    def fake(item: GenerationPlanItem, plan: GenerationPlan, **_: Any) -> InstrumentOutcome:
        on_bar = _["on_bar"]
        on_bar(BarOutcome(item.inst_id, START, "ok", called=True, cached=False, skipped=False))
        on_bar(
            BarOutcome(item.inst_id, START, "parse_error", called=True, cached=False, skipped=False)
        )
        on_bar(BarOutcome(item.inst_id, START, "failed", called=True, cached=False, skipped=False))
        on_bar(BarOutcome(item.inst_id, START, "ok", called=False, cached=True, skipped=False))
        return _outcome(
            item, total_bars=4, generated=4, model_calls=3, cached=1, failed=1, missing=2
        )

    monkeypatch.setattr("app.jobs.agent_decisions.run_instrument", fake)
    queue = AgentDecisionQueue(chat=lambda _: "", runner=lambda task: task())

    view = queue.submit(_plan())

    assert view.status == "succeeded"
    assert view.total_bars == 8  # 两个标的 × 4 根
    assert view.generated_bars == 8
    assert view.failed_bars == 2
    assert view.missing_bars == 4
    assert view.model_calls == 6
    assert view.cached_bars == 2
    assert [item.status for item in view.items] == ["succeeded", "succeeded"]


def test_one_instrument_failure_does_not_stop_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    """一个标的抛错 → 该标的记 failed、整批记 failed，另一个标的照常完成。"""

    def fake(item: GenerationPlanItem, plan: GenerationPlan, **_: Any) -> InstrumentOutcome:
        if item.inst_id == "INST-0":
            raise RuntimeError("数据库写失败")
        return _outcome(item, total_bars=1, generated=1, model_calls=1)

    monkeypatch.setattr("app.jobs.agent_decisions.run_instrument", fake)
    queue = AgentDecisionQueue(chat=lambda _: "", runner=lambda task: task())

    view = queue.submit(_plan())

    assert view.status == "failed"
    assert view.error is not None and "INST-0" in view.error
    assert [item.status for item in view.items] == ["failed", "succeeded"]
    assert view.generated_bars == 1


def test_unknown_batch_returns_none() -> None:
    queue = AgentDecisionQueue(chat=lambda _: "", runner=lambda task: task())

    assert queue.get("agj_missing") is None
