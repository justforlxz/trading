"""逐根生成接口：受理、进度、缓存零调用、断点续跑、失败统计与前置上限。

本模块标 `dedicated_database`：生成按标的并行，工作线程各自连库。共用的 savepoint 会话
是「一条连接 + 一个事务」，工作线程看不到里面的未提交数据，只有独立库才能如实复现
生产的多线程写路径。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Lock
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent import DECISION_STATUSES, AgentChatError, AgentDecisionRow, save_agent_config
from app.core import Bar, Timeframe
from app.db import session_scope
from app.instrument import sync_instruments
from app.jobs import AgentDecisionQueue
from app.main import create_app
from app.market import upsert_candles
from tests.factories.instruments import make_ref, make_swap_ref
from tests.fakes.on_demand import RecordingScheduler

pytestmark = pytest.mark.dedicated_database

DAY = timedelta(days=1)
START = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
BARS = 60
SPOT_ID = "XAAPL-USDT"
SWAP_ID = "AAPL-USDT-SWAP"
CRYPTO_ID = "XBTC-USDT"
INST_IDS = (CRYPTO_ID, SPOT_ID, SWAP_ID)


def _seed() -> None:
    """三个标的各 60 根日线；收盘价从 100 起每根 +1，方便核对最后价。"""

    sync_instruments(
        [
            make_ref(inst_id=SPOT_ID),
            make_swap_ref(inst_id=SWAP_ID),
            make_ref(inst_id=CRYPTO_ID, base_ccy="XBTC", inst_category="1"),
        ]
    )
    for inst_id, source in (
        (SPOT_ID, "okx_spot"),
        (SWAP_ID, "okx_swap"),
        (CRYPTO_ID, "okx_spot"),
    ):
        upsert_candles(
            [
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
                for index in range(BARS)
            ]
        )


class FakeChat:
    """带锁的假端点：工作线程并行调用，计数必须线程安全。"""

    def __init__(self, *, fail_at: int | None = None) -> None:
        self._lock = Lock()
        self._calls = 0
        self._fail_at = fail_at

    def __call__(self, messages: Sequence[Any]) -> str:
        with self._lock:
            self._calls += 1
            index = self._calls
        if self._fail_at is not None and index == self._fail_at:
            raise AgentChatError("上游返回 500，已尝试 3 次")
        return json.dumps(
            {
                "action": "buy",
                "weight": "0.5",
                "target_price": "200",
                "stop_price": "50",
                "confidence": "0.6",
                "reason": "测试用",
            }
        )

    @property
    def calls(self) -> int:
        with self._lock:
            return self._calls


def _client(chat: FakeChat) -> TestClient:
    """就地执行（不另起线程）+ 假端点：断言落在同一次请求里，不必等线程。"""

    queue = AgentDecisionQueue(chat=chat, runner=lambda task: task())
    return TestClient(create_app(on_demand_sync=RecordingScheduler(), agent_decision_queue=queue))


def _body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "inst_ids": list(INST_IDS),
        "bar": "1d",
        "start_date": START.date().isoformat(),
        "end_date": (START + DAY * (BARS - 1)).date().isoformat(),
        "template_id": "t1",
    }
    body.update(overrides)
    return body


def _row_count(*run_keys: str) -> int:
    with session_scope() as session:
        return int(
            session.scalar(
                select(func.count())
                .select_from(AgentDecisionRow)
                .where(AgentDecisionRow.run_key.in_(run_keys))
            )
            or 0
        )


def _content(run_key: str) -> list[tuple[Any, ...]]:
    """按 (标的, 时点) 排序后的可比较内容：两次生成逐项相等即为复现。"""

    with session_scope() as session:
        rows = list(
            session.scalars(
                select(AgentDecisionRow)
                .where(AgentDecisionRow.run_key == run_key)
                .order_by(AgentDecisionRow.inst_id, AgentDecisionRow.as_of)
            )
        )
    return [
        (
            row.inst_id,
            row.as_of,
            row.prompt_hash,
            row.action,
            row.weight,
            row.confidence,
            row.response_raw,
        )
        for row in rows
    ]


@pytest.fixture(autouse=True)
def _agent_model() -> None:
    save_agent_config(model="group/flash")


def test_batch_persists_one_row_per_bar_per_instrument() -> None:
    """AC1：三个标的 × 60 根 → `agent_decisions` 180 行，进度如实对得上。"""

    _seed()
    chat = FakeChat()
    with _client(chat) as client:
        response = client.post("/api/agent-decisions", json=_body(run_key="ac1"))

        assert response.status_code == 202, response.text
        progress = response.json()
        assert progress["status"] == "succeeded"
        assert progress["total_bars"] == BARS * len(INST_IDS)
        assert progress["generated_bars"] == BARS * len(INST_IDS)
        assert progress["model_calls"] == BARS * len(INST_IDS)
        assert progress["cached_bars"] == 0
        assert progress["failed_bars"] == 0
        assert progress["missing_bars"] == 0
        assert chat.calls == BARS * len(INST_IDS)

        counted = _row_count(*(f"ac1:{inst_id}" for inst_id in INST_IDS))
        assert counted == BARS * len(INST_IDS)

        again = client.get(f"/api/agent-decisions/{progress['batch_id']}")
        assert again.status_code == 200
        assert again.json()["generated_bars"] == progress["generated_bars"]


def test_second_batch_hits_the_cache_and_calls_no_model() -> None:
    """AC2：同参数再跑一次（新批次）→ 模型调用 0 次，两次落库内容一致。"""

    _seed()
    chat = FakeChat()
    with _client(chat) as client:
        first = client.post("/api/agent-decisions", json=_body(run_key="first")).json()
        calls_after_first = chat.calls
        second = client.post("/api/agent-decisions", json=_body(run_key="second")).json()

    assert first["model_calls"] == BARS * len(INST_IDS)
    assert second["model_calls"] == 0
    assert second["cached_bars"] == BARS * len(INST_IDS)
    assert chat.calls == calls_after_first
    for inst_id in INST_IDS:
        assert _content(f"first:{inst_id}") == _content(f"second:{inst_id}")


def test_resubmitting_the_same_batch_resumes_without_calling_the_model() -> None:
    """AC3：同一 `run_key` 重提 → 全部命中已生成的行，0 次调用、行数不变。"""

    _seed()
    chat = FakeChat()
    with _client(chat) as client:
        client.post("/api/agent-decisions", json=_body(run_key="resume"))
        calls_before = chat.calls
        before = _row_count(*(f"resume:{inst_id}" for inst_id in INST_IDS))

        progress = client.post("/api/agent-decisions", json=_body(run_key="resume")).json()

        after = _row_count(*(f"resume:{inst_id}" for inst_id in INST_IDS))

    assert progress["generated_bars"] == BARS * len(INST_IDS)
    assert progress["model_calls"] == 0
    assert chat.calls == calls_before
    assert before == after == BARS * len(INST_IDS)


def test_failed_call_is_recorded_as_hold_and_counted_as_missing() -> None:
    """AC4：注入一次 500 → 该根记 `failed`，批次继续，统计里缺 1 根。"""

    _seed()
    chat = FakeChat(fail_at=5)
    with _client(chat) as client:
        progress = client.post("/api/agent-decisions", json=_body(run_key="failed")).json()

    assert progress["status"] == "succeeded"
    assert progress["failed_bars"] == 1
    assert progress["missing_bars"] == 1
    assert progress["generated_bars"] == BARS * len(INST_IDS)

    with session_scope() as session:
        failed = list(
            session.scalars(
                select(AgentDecisionRow).where(
                    AgentDecisionRow.run_key.like("failed:%"),
                    AgentDecisionRow.response_status == "failed",
                )
            )
        )
    assert len(failed) == 1
    assert failed[0].response_status in DECISION_STATUSES
    assert failed[0].action == "hold"
    assert failed[0].weight == Decimal(0)
    assert failed[0].response_raw is None
    assert json.loads(failed[0].warnings)[0].startswith("chat_error: ")


def test_requests_over_the_batch_limit_are_rejected_before_any_row_is_written() -> None:
    """AC5：一个标的的一分钟线两天 = 2,880 根，在前置校验被拒并说清上限。"""

    _seed()
    chat = FakeChat()
    with _client(chat) as client:
        response = client.post(
            "/api/agent-decisions",
            json=_body(
                run_key="toolarge",
                inst_ids=[SPOT_ID],
                bar="1m",
                start_date="2026-07-01",
                end_date="2026-07-02",
            ),
        )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "2880" in detail
    assert "单批次上限 500 根" in detail
    assert chat.calls == 0
    assert _row_count(f"toolarge:{SPOT_ID}") == 0


def test_unknown_batch_is_404() -> None:
    with _client(FakeChat()) as client:
        response = client.get("/api/agent-decisions/agj_does-not-exist")

    assert response.status_code == 404
