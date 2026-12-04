"""AI 分析接口：完整响应、缓存命中、入场区间判定、持仓语境降级与失败不落半截数据。

模型调用全部打桩（本机没有 `AGENT_API_KEY` / `AGENT_BASE_URL`），但**除模型以外**的
每一环都走真实路径：标的与 K 线走业务写入、新闻走 `save_candidates` 落库、持仓走
`record_exchange_snapshot`。响应里的每个字段都来自真实读库，不是手写的形状。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.agent import AgentChatError, ChatExchange
from app.agent.model import InstrumentAdviceRow
from app.core import AccountSnapshot, Bar, ExchangePosition, Timeframe
from app.db import session_scope
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.news.store import NewsCandidate, NewsMatch, save_candidates
from app.positions import record_exchange_snapshot
from tests.factories.instruments import make_swap_ref

INST_ID = "ASTS-USDT-SWAP"
BARS = 30
DAY = timedelta(days=1)
#: 最后一根已完结日线的收盘时刻；分析时点由它决定（不是墙上时间），缓存才能命中。
AS_OF = (datetime.now(UTC) - timedelta(days=1)).replace(hour=16, minute=0, second=0, microsecond=0)
#: 收盘价序列：最后一根 30.15，与 PL 实测的输入一致。
CLOSES = [Decimal(30) + Decimal(index) * Decimal("0.005") for index in range(BARS - 1)] + [
    Decimal("30.15")
]


class FakeModel:
    """可数的假模型：按调用顺序返回预设回复，也能抛错模拟超时。"""

    def __init__(self, *replies: str | Exception) -> None:
        self.calls = 0
        self._replies = list(replies)

    def __call__(self, messages: Sequence[Any], **kwargs: Any) -> ChatExchange:
        self.calls += 1
        reply = self._replies[min(self.calls - 1, len(self._replies) - 1)]
        if isinstance(reply, Exception):
            raise reply
        return ChatExchange(reply=reply, model="group/flash")


def _reply(**overrides: Any) -> str:
    payload: dict[str, Any] = {
        "action": "open_long",
        "confidence": 0.62,
        "entry_low": 29.4,
        "entry_high": 30.3,
        "stop_price": 27.0,
        "target_price": 34.5,
        "sentiment": "bullish",
        "sentiment_score": 0.35,
        "reasons": [
            "价格站上MA20并自低点反弹，短线趋势转强",
            "RSI中性，未明显超买，仍有上行空间",
            "新闻情绪偏多但波动风险高，轻仓并严格止损",
        ],
        "news_refs": [1, 2],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def _seed_market() -> None:
    """登记标的并写入 30 根已完结日线（来源与永续类别一致）。"""

    sync_instruments(
        [
            make_swap_ref(
                inst_id=INST_ID,
                ct_val_ccy="ASTS",
                quote_ccy="USDT",
                settle_ccy="USDT",
            )
        ]
    )
    upsert_candles(
        [
            Bar(
                inst_id=INST_ID,
                timeframe=Timeframe.parse("1d"),
                open_time=AS_OF - DAY * (BARS - 1 - index),
                open=close,
                high=close,
                low=close,
                close=close,
                volume=Decimal("1000"),
                confirm=True,
                source="okx_swap",
            )
            for index, close in enumerate(CLOSES)
        ]
    )


def _seed_news() -> None:
    """两条真实新闻：编号 1 是 12-01 的，编号 2 是 11-30 的（按发布时间倒序）。"""

    save_candidates(
        [
            NewsCandidate(
                url_canonical="https://example.com/news/asts-deal",
                title="ASTS 与运营商达成新协议",
                summary="正文不进入提示词",
                source_engine="searxng",
                source_domain="example.com",
                published_at=datetime(2026, 12, 1, tzinfo=UTC),
                fingerprint="f1",
                matches=(NewsMatch(inst_id=INST_ID, query="ASTS"),),
            ),
            NewsCandidate(
                url_canonical="https://example.com/news/asts-launch",
                title="ASTS 卫星发射窗口确定",
                summary=None,
                source_engine="searxng",
                source_domain="example.com",
                published_at=datetime(2026, 11, 30, tzinfo=UTC),
                fingerprint="f2",
                matches=(NewsMatch(inst_id=INST_ID, query="ASTS"),),
            ),
        ],
        now=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
    )


def _seed_five_news() -> None:
    """再补 5 条更晚发布的新闻：提示词里的编号就是 1..5，1 是最新的一条。"""

    save_candidates(
        [
            NewsCandidate(
                url_canonical=f"https://example.com/news/bulk-{index}",
                title=f"ASTS 批量新闻 #{index}",
                summary=None,
                source_engine="searxng",
                source_domain="example.com",
                published_at=datetime(2026, 12, 20 - index, tzinfo=UTC),
                fingerprint=f"bulk{index}",
                matches=(NewsMatch(inst_id=INST_ID, query="ASTS"),),
            )
            for index in range(1, 6)
        ],
        now=datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
    )


def _seed_position(size: str = "0.63") -> None:
    """写入一条账户快照与一条永续多头持仓，让分析带持仓语境。"""

    record_exchange_snapshot(
        captured_at=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        source="okx_ws",
        snapshot=AccountSnapshot(
            currency="USDT",
            equity=Decimal("10000"),
            available_equity=Decimal("9000"),
            cash_balance=Decimal("9000"),
            unrealized_pnl=Decimal("0"),
            used_margin=Decimal("1000"),
            available_margin=Decimal("9000"),
            margin_ratio=Decimal("0.1"),
        ),
        positions=[
            ExchangePosition(
                pos_id="pos-1",
                inst_id=INST_ID,
                pos_side="long",
                size=Decimal(size),
                avg_px=Decimal("38.06"),
                mark_px=Decimal("30.15"),
                upl=Decimal("-5"),
                upl_ratio=Decimal("-0.2"),
                lever=Decimal("3"),
                mgn_mode="cross",
                liq_px=None,
                margin=Decimal("100"),
            )
        ],
    )


def _advice_calls() -> int:
    with session_scope() as session:
        return session.execute(select(func.count()).select_from(InstrumentAdviceRow)).scalar_one()


def _post(
    client: TestClient,
    *,
    force: bool = False,
    template_id: str = "t1",
    inst_id: str = INST_ID,
) -> Any:
    return client.post(
        f"/api/instruments/{inst_id}/advice",
        json={"bar": "1d", "template_id": template_id, "force": force},
    )


@pytest.fixture()
def market(client: TestClient) -> TestClient:
    _seed_market()
    _seed_news()
    return client


@pytest.fixture()
def five_news_market(market: TestClient) -> TestClient:
    """提示词里给模型 5 条新闻，用来覆盖「引用编号不是 1..N 前缀」的缓存往返。"""

    _seed_five_news()
    return market


def test_advice_returns_a_complete_response(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1：一次调用返回完整结构，`elapsed_ms` 有值。"""

    model = FakeModel(_reply())
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    response = _post(market)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["inst_id"] == INST_ID
    # 分析时点 = 最后一根已完结 K 线的收盘时刻（`open_time + 1d`），不是墙上时间。
    assert body["as_of"] == (AS_OF + DAY).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert body["advice"]["action"] == "open_long"
    assert body["advice"]["confidence"] == "0.62"
    assert body["advice"]["entry_low"] == "29.4"
    assert body["advice"]["entry_high"] == "30.3"
    assert body["advice"]["stop_price"] == "27"
    assert body["advice"]["target_price"] == "34.5"
    assert body["advice"]["sentiment"] == "bullish"
    assert body["advice"]["news_refs"] == [1, 2]
    assert body["entry_status"] == "in_range"
    assert body["context"]["last"] == "30.15"
    assert body["context"]["position_side"] == "flat"
    assert body["model"] == "group/flash"
    assert body["elapsed_ms"] >= 0
    assert body["cached"] is False
    assert model.calls == 1
    assert _advice_calls() == 1


def test_advice_hits_the_cache_without_calling_the_model(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2：第二次 `force=false` 命中缓存，模型调用次数不增加。"""

    model = FakeModel(_reply())
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    first = _post(market).json()
    second = _post(market).json()

    assert first["cached"] is False
    assert second["cached"] is True
    assert model.calls == 1
    assert _advice_calls() == 1
    # 缓存命中的响应与首次逐字段一致（除 `cached`）。
    assert {**second, "cached": False} == first


@pytest.mark.parametrize(
    ("entry_low", "entry_high", "expected"),
    [
        (10.0, 20.0, "above"),
        (29.4, 30.3, "in_range"),
        (40.0, 50.0, "below"),
    ],
)
def test_entry_status_covers_three_cases(
    market: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    entry_low: float,
    entry_high: float,
    expected: str,
) -> None:
    """AC3：现价落在区间上沿之上 / 区间内 / 下沿之下，各返回对应判定。"""

    model = FakeModel(_reply(entry_low=entry_low, entry_high=entry_high))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    body = _post(market, force=True).json()

    assert body["entry_status"] == expected
    assert Decimal(body["advice"]["entry_low"]) == Decimal(str(entry_low))
    assert Decimal(body["advice"]["entry_high"]) == Decimal(str(entry_high))


def test_action_degrades_to_hold_when_position_exists(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC4：有持仓时 `open_long` 视为校验失败并降级为 `hold`。"""

    _seed_position()
    model = FakeModel(_reply(action="open_long"))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    body = _post(market).json()

    assert body["advice"]["action"] == "hold"
    assert body["context"]["position_side"] == "long"
    assert body["context"]["position_qty"] == "0.63"


def test_position_action_survives_when_position_exists(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有持仓时 `add` 是合法动作，不被降级。"""

    _seed_position()
    model = FakeModel(_reply(action="add"))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    assert _post(market).json()["advice"]["action"] == "add"


def test_model_timeout_returns_a_readable_error_and_writes_nothing(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC5：模型超时返回可读错误，且不写半截数据。"""

    model = FakeModel(AgentChatError("请求超时（60 秒）"))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    response = _post(market)

    assert response.status_code == 502
    assert response.json()["detail"]
    assert _advice_calls() == 0


def test_unparseable_reply_returns_a_readable_error(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回复无法解析时同样失败，不降级成一条编造的建议。"""

    model = FakeModel("这不是 JSON")
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    response = _post(market)

    assert response.status_code == 502
    assert _advice_calls() == 0


def test_news_refs_resolve_to_titles_and_urls(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC6：`news_refs` 编号能在明细里对上标题与 URL。"""

    model = FakeModel(_reply(news_refs=[2, 1]))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    body = _post(market).json()

    assert body["advice"]["news_refs"] == [1, 2]
    assert [item["index"] for item in body["news_refs"]] == [1, 2]
    assert body["news_refs"][0]["title"] == "ASTS 与运营商达成新协议"
    assert body["news_refs"][0]["url"] == "https://example.com/news/asts-deal"
    assert body["news_refs"][0]["published"] == "2026-12-01"
    assert body["news_refs"][1]["title"] == "ASTS 卫星发射窗口确定"


def test_unknown_template_returns_404(market: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    model = FakeModel(_reply())
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    response = _post(market, template_id="nope")

    assert response.status_code == 404
    assert model.calls == 0


def test_unknown_instrument_returns_404(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = FakeModel(_reply())
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    response = _post(market, inst_id="NOPE-USDT-SWAP")

    assert response.status_code == 404
    assert model.calls == 0


def test_force_true_replaces_the_stored_advice(
    market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`force=true` 重新调模型并覆盖同一缓存键，表里仍然只有一行。"""

    model = FakeModel(_reply(action="open_long"), _reply(action="open_short"))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    first = _post(market).json()
    second = _post(market, force=True).json()

    assert first["advice"]["action"] == "open_long"
    assert second["advice"]["action"] == "open_short"
    assert second["cached"] is False
    assert model.calls == 2
    assert _advice_calls() == 1


def test_cached_advice_keeps_non_prefix_news_refs(
    five_news_market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归（REQUEST CHANGES）：缓存命中时不能用「被引用的明细」反推给模型的新闻条数。

    模型在 5 条新闻里只引用第 3、4 条时，落库的 `news_refs` 明细只有 2 条；拿它当
    `news_count` 重新校验原文，编号 3、4 会被判成越界而被丢掉——同一份输入在缓存路径上
    给出另一份结论。
    """

    model = FakeModel(_reply(news_refs=[3, 4]))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    first = _post(five_news_market).json()
    second = _post(five_news_market).json()

    assert first["advice"]["news_refs"] == [3, 4]
    assert [item["index"] for item in first["news_refs"]] == [3, 4]
    assert second["cached"] is True
    assert model.calls == 1
    assert {**second, "cached": False} == first


def test_cached_advice_keeps_sentiment_when_no_news_is_referenced(
    five_news_market: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归（REQUEST CHANGES）：有新闻但一条都没引用时，情绪不能被清空。

    `news_refs` 明细为空会被当成「这次没有新闻」，情绪字段因此归空；真实情况是给了
    5 条新闻、模型只是没有引用。
    """

    model = FakeModel(_reply(news_refs=[]))
    monkeypatch.setattr("app.agent.advice.chat_exchange", model)

    first = _post(five_news_market).json()
    second = _post(five_news_market).json()

    assert first["advice"]["sentiment"] == "bullish"
    assert first["advice"]["sentiment_score"] == "0.35"
    assert second["advice"]["sentiment"] == "bullish"
    assert second["advice"]["sentiment_score"] == "0.35"
    assert {**second, "cached": False} == first
