"""扫描类提醒的通知：新建、重新激活与恢复都要进同一条通知管线。

扫描本身只写库，把要发的提醒放进 `ScanResult.notifications`；装配层（提醒接口与行情
调度）在事务提交之后交给事件总线。本文件用假通道断言这些提醒真的发得出去，并确认
「被订阅过滤」与「投递失败」在台账与日志里可区分。

同一 `(标的, 规则)` 在后续轮次里新建的提醒也必须发得出去：事件不带 `state`，不走
`dedupe` 的「标的 + 规则」状态机，否则第二轮的新提醒会被当成重复丢掉，而同一轮里
旧提醒的恢复通知反而发出去，变成「条件仍然成立，却收到已恢复」。

行情偏离与 K 线两条来源的用例在 `tests/events/` 里，本文件不改它们的口径。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.alerts import AlertNotification, scan_market_alerts
from app.alerts.service import ScanResult
from app.api.routes import alerts as alerts_routes
from app.core import Bar, Timeframe
from app.events import (
    DeliveryDigest,
    DomainEvent,
    build_pipeline,
    emit_alert,
    install,
    uninstall,
)
from app.events.sinks.base import DeliveryResult
from app.events.sinks.digest import MergeWindow
from app.events.sinks.registry import SinkRegistry
from app.jobs import market_data as jobs_module
from app.market import upsert_candles

#: 固定「现在」：所有日线的开盘时间都排在它之前 120 天以内。
NOW = datetime(2026, 11, 20, 21, 30, tzinfo=UTC)
BASE = NOW - timedelta(days=100)
#: 基线波幅：ATR20 恰好是收盘价的 2.82%。
RANGE_PCT = Decimal("0.0282")
#: 4 倍 ATR20 的单日涨幅：落在紧急级，必然产出一条 `market` 提醒。
SURGE = Decimal("111.4")


class _FixedClock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


class RecordingSink:
    """记下收到的每一次投递。"""

    name = "recording"

    def __init__(self) -> None:
        self.digests: list[DeliveryDigest] = []

    async def deliver(self, digest: DeliveryDigest) -> DeliveryResult:
        self.digests.append(digest)
        return DeliveryResult(channel=self.name, status="delivered")


class TelegramLikeSink(RecordingSink):
    """借用真实通道名：订阅过滤按 `telegram` 的默认清单生效。"""

    name = "telegram"


class BrokenSink(RecordingSink):
    name = "recording"

    async def deliver(self, digest: DeliveryDigest) -> DeliveryResult:
        raise RuntimeError("上游不可达")


class MemoryRecorder:
    """不写库的投递台账；断言「投递失败」与「被订阅过滤」两条路径的差别。"""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str | None]] = []

    async def __call__(self, result: DeliveryResult, alert_id: str | None) -> None:
        self.rows.append((result.channel, result.status, result.error))


def _bar(index: int, close: Decimal, *, symbol: str = "^SOX") -> Bar:
    half = close * RANGE_PCT / 2
    return Bar(
        inst_id=symbol,
        timeframe=Timeframe.parse("1d"),
        open_time=BASE + timedelta(days=index),
        open=close,
        high=close + half,
        low=close - half,
        close=close,
        volume=Decimal("1"),
        confirm=True,
        source="yahoo",
    )


def _seed_index(closes: list[Decimal], *, symbol: str = "^SOX") -> None:
    upsert_candles([_bar(index, close, symbol=symbol) for index, close in enumerate(closes)])


def _append_bar(index: int, close: Decimal, *, symbol: str = "^SOX") -> None:
    """在已有序列后面补一根：不重写基线，只加新的一天。"""

    upsert_candles([_bar(index, close, symbol=symbol)])


def _baseline() -> list[Decimal]:
    """21 根收平的日线：ATR20 的基线是 2.82%。"""

    return [Decimal("100")] * 21


def _scan(day: int) -> ScanResult:
    return scan_market_alerts(clock=_FixedClock(BASE + timedelta(days=day)))


def _deliver(
    *results: ScanResult,
    sink: RecordingSink | None = None,
) -> tuple[list[DeliveryDigest], MemoryRecorder]:
    """按装配层的做法把扫描产出的提醒交给事件总线，等到投递落定。

    多轮扫描一起投递才能复现「上一轮放过同一状态、下一轮又有新提醒」这条路。
    合并窗口设为 0：一次会话里要造好几条同一通道、同一标的、同一类型的通知。
    """

    channel = sink or RecordingSink()
    recorder = MemoryRecorder()
    registry = SinkRegistry([channel], recorder=recorder, window=MergeWindow(window=timedelta(0)))
    expected = sum(len(result.notifications) for result in results)

    async def scenario() -> None:
        install(build_pipeline(sinks=registry))
        try:
            for result in results:
                for notification in result.notifications:
                    emit_alert(notification)
            for _ in range(200):
                if len(channel.digests) >= expected:
                    break
                await asyncio.sleep(0.01)
        finally:
            uninstall()

    asyncio.run(scenario())
    return channel.digests, recorder


def test_a_scan_created_alert_reaches_a_sink() -> None:
    """AC4：扫描创建提醒之后，注入的假通道收到同一条提醒。"""

    _seed_index([*_baseline(), SURGE])

    result = _scan(21)

    assert result.created == 1
    assert [notification.alert["status"] for notification in result.notifications] == ["pending"]
    digests, recorder = _deliver(result)
    assert [(item.alert["type"], item.alert["status"]) for item in digests[0].items] == [
        ("market", "pending")
    ]
    assert recorder.rows == [("recording", "delivered", None)]


def test_a_repeated_scan_does_not_republish() -> None:
    """同一轮没有新提醒时不产生通知：扫描次次都跑，消息不能次次都发。"""

    _seed_index([*_baseline(), SURGE])
    assert _scan(21).notifications

    again = _scan(21)

    assert again.created == 0
    assert again.notifications == ()
    digests, recorder = _deliver(again)
    assert digests == []
    assert recorder.rows == []


def test_a_recovered_alert_is_published_as_a_recovery_notice() -> None:
    """AC3：条件恢复时也发一条，正文说「已恢复」，而不是静默消失。"""

    _seed_index([*_baseline(), SURGE])
    assert _scan(21).notifications

    # 异动之后价格收平：这一轮没有新候选，旧提醒被判为过期。
    _append_bar(22, Decimal("111.4"))
    recovery = _scan(22)

    assert recovery.expired == 1
    cleared = recovery.notifications[0].alert
    assert cleared["status"] == "expired"
    assert "已恢复" in str(cleared["detail"])

    digests, _ = _deliver(recovery)
    assert [item.alert["status"] for item in digests[0].items] == ["expired"]


def test_recovery_is_not_swallowed_by_the_merge_window() -> None:
    """同一窗口里先触发后恢复：两条都要发出去，恢复不被当成重复项挡下。"""

    sink = RecordingSink()
    registry = SinkRegistry([sink], recorder=MemoryRecorder())

    async def scenario() -> None:
        await registry.deliver_round([_alert_event("pending")])
        await registry.deliver_round([_alert_event("expired")])

    asyncio.run(scenario())

    assert [item.alert["status"] for digest in sink.digests for item in digest.items] == [
        "pending",
        "expired",
    ]


def test_a_new_alert_in_the_next_round_is_not_dropped_as_a_repeat() -> None:
    """同一 (标的, 规则) 第二轮新建的提醒必须发出去，旧提醒的恢复通知也要发。

    审查退回的阻断问题：事件带 `state` 时，`dedupe` 按「标的 + 规则」只放行状态变化，
    第二轮的新提醒（状态仍是「已触发」）被丢掉，而同一轮里旧提醒过期产出的恢复通知
    反而发了出去——条件仍然成立，用户却收到「已恢复」。
    """

    _seed_index([*_baseline(), SURGE])  # 第 21 天：4.04 倍 ATR → 紧急级
    first = _scan(21)
    assert [item.alert["severity"] for item in first.notifications] == ["critical"]

    # 第 22 天：+8%，2.68 倍 ATR → 警告级；同一条规则的旧提醒在这一轮过期。
    _append_bar(22, Decimal("120.31"))
    second = _scan(22)

    assert sorted(str(item.alert["status"]) for item in second.notifications) == [
        "expired",
        "pending",
    ]

    digests, _ = _deliver(first, second)

    assert [str(item.alert["status"]) for digest in digests for item in digest.items] == [
        "pending",
        "pending",
        "expired",
    ]


def test_a_reopened_alert_is_published_again() -> None:
    """条件恢复后再成立：沿用同一行重新激活，通知仍要发出去。"""

    _seed_index([*_baseline(), SURGE])
    first = _scan(21)
    alert_id = str(first.notifications[0].alert["id"])

    _append_bar(22, Decimal("111.4"))  # 收平：旧提醒过期
    assert _scan(22).expired == 1

    _append_bar(23, Decimal("125"))  # 再涨 12.2%：同一方向、同一紧急级再次成立
    reopened = _scan(23)

    assert reopened.created == 1
    assert [str(item.alert["id"]) for item in reopened.notifications] == [alert_id]
    assert [str(item.alert["status"]) for item in reopened.notifications] == ["pending"]

    digests, _ = _deliver(reopened)
    assert [str(item.alert["status"]) for item in digests[0].items] == ["pending"]


def test_a_failing_channel_is_recorded_as_failed() -> None:
    """AC5（单测层）：投递失败要在台账里留下 `failed` 与原因。"""

    _seed_index([*_baseline(), SURGE])

    digests, recorder = _deliver(_scan(21), sink=BrokenSink())

    assert digests == []
    assert recorder.rows == [("recording", "failed", "上游不可达")]


def test_a_subscription_filtered_alert_is_logged_not_recorded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """被订阅挡下的不写台账，但日志里要能看出是订阅说不要，不是投递失败。"""

    _seed_index([*_baseline(), SURGE])

    with caplog.at_level(logging.INFO, logger="app.events.sinks.registry"):
        digests, recorder = _deliver(_scan(21), sink=TelegramLikeSink())

    # telegram 的默认订阅只收 risk / strategy：market 被挡下。
    assert digests == []
    assert recorder.rows == []
    assert "订阅过滤掉了本轮" in caplog.text


def test_the_alerts_endpoint_publishes_what_the_scan_produced(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """提醒接口是扫描类提醒的装配点：扫描产出什么就发什么。"""

    published: list[AlertNotification] = []
    notification = _scan_notification()
    monkeypatch.setattr(alerts_routes, "scan_alerts", lambda: ScanResult(1, 0, (notification,)))
    monkeypatch.setattr(alerts_routes, "emit_alert", published.append)

    response = client.get("/api/alerts", params={"status": "pending"})

    assert response.status_code == 200, response.text
    assert published == [notification]


def test_a_non_pending_query_does_not_publish(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """查历史提醒不触发扫描，因此也不会凭空发通知。"""

    published: list[AlertNotification] = []

    def explode() -> ScanResult:
        raise AssertionError("非 pending 查询不该扫描")

    monkeypatch.setattr(alerts_routes, "scan_alerts", explode)
    monkeypatch.setattr(alerts_routes, "emit_alert", published.append)

    response = client.get("/api/alerts", params={"status": "expired"})

    assert response.status_code == 200, response.text
    assert published == []


def test_the_market_scan_job_publishes_what_the_scan_produced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """行情调度的扫描同样是装配点：收盘数据落地后产出的提醒要发出去。"""

    published: list[AlertNotification] = []
    notification = _scan_notification()
    monkeypatch.setattr(
        jobs_module, "scan_market_alerts", lambda: ScanResult(1, 0, (notification,))
    )
    monkeypatch.setattr(jobs_module, "emit_alert", published.append)

    jobs_module.MarketDataScheduler().run_market_alert_scan()

    assert published == [notification]


def _scan_notification() -> AlertNotification:
    return AlertNotification(
        rule_id="market_sox_change",
        alert={
            "id": "al_test",
            "type": "market",
            "severity": "critical",
            "instrument_id": None,
            "rule_id": "market_sox_change",
            "title": "费城半导体 单日上涨 11.40%",
            "detail": "费城半导体（^SOX）单日上涨 11.40%",
            "status": "pending",
        },
        occurred_at=NOW,
    )


def _alert_event(status: str) -> DomainEvent:
    return DomainEvent(
        kind="alert",
        inst_id="XAAPL-USDT",
        payload={
            "rule_id": "market_sox_change",
            "state": "triggered" if status == "pending" else "cleared",
            "alert": {
                "id": "al_1",
                "type": "market",
                "severity": "warning",
                "instrument_id": "XAAPL-USDT",
                "status": status,
                "detail": "指数单日涨跌跨过 ATR 门槛",
            },
        },
        occurred_at=NOW,
    )
