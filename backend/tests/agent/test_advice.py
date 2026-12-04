"""分析建议的纯函数：入场区间判定与响应校验。

这两项都是「服务端必须自己算」的判定（见 MKACG-1045）：`entry_status` 不采信模型的
自我描述，`action` 必须带持仓语境。用例逐条钉住降级结果与 warning 名，坏响应因此
不会悄悄变成一条看起来正常的建议。
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from app.agent.advice import (
    ENTRY_ABOVE,
    ENTRY_BELOW,
    ENTRY_IN_RANGE,
    ENTRY_UNKNOWN,
    entry_status,
    risk_reward,
)
from app.agent.response import validate_advice
from app.core import UpstreamError


def _reply(**overrides: object) -> str:
    """一份合法的模型回复；用例只覆盖要测的字段。"""

    payload: dict[str, object] = {
        "action": "open_long",
        "confidence": 0.62,
        "entry_low": 29.4,
        "entry_high": 30.3,
        "stop_price": 27.0,
        "target_price": 34.5,
        "sentiment": "bullish",
        "sentiment_score": 0.35,
        "reasons": ["价格站上MA20并自低点反弹，短线趋势转强"],
        "news_refs": [1],
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------- entry_status


def test_entry_status_in_range_when_price_between_bounds() -> None:
    assert entry_status(Decimal("30.15"), Decimal("29.4"), Decimal("30.3")) == ENTRY_IN_RANGE


def test_entry_status_above_when_price_over_upper_bound() -> None:
    assert entry_status(Decimal("31"), Decimal("29.4"), Decimal("30.3")) == ENTRY_ABOVE


def test_entry_status_below_when_price_under_lower_bound() -> None:
    assert entry_status(Decimal("29.16"), Decimal("29.4"), Decimal("30.3")) == ENTRY_BELOW


@pytest.mark.parametrize(
    ("last", "low", "high"),
    [
        (None, Decimal("29.4"), Decimal("30.3")),
        (Decimal("30"), None, Decimal("30.3")),
        (Decimal("30"), Decimal("29.4"), None),
    ],
)
def test_entry_status_unknown_without_both_bounds(
    last: Decimal | None, low: Decimal | None, high: Decimal | None
) -> None:
    """缺任一价格时判定不了；编一个「区间内」就是假数据。"""

    assert entry_status(last, low, high) == ENTRY_UNKNOWN


# ---------------------------------------------------------------- risk_reward


def test_risk_reward_uses_entry_midpoint_for_long() -> None:
    # (34.50 - 29.85) / (29.85 - 27.00) = 1.63
    ratio = risk_reward(
        "open_long", Decimal("29.40"), Decimal("30.30"), Decimal("27.00"), Decimal("34.50")
    )

    assert ratio == Decimal("1.63")


def test_risk_reward_follows_short_position_on_add() -> None:
    # 空头：止损在上方（33.00）、目标在下方（24.00），报酬 / 风险 = 5.85 / 3.15
    ratio = risk_reward(
        "add",
        Decimal("29.40"),
        Decimal("30.30"),
        Decimal("33.00"),
        Decimal("24.00"),
        "short",
    )

    assert ratio == Decimal("1.86")


def test_risk_reward_one_sided_entry_uses_that_price() -> None:
    # 只有下沿时以它为入场价：(34.50 - 29.40) / (29.40 - 27.00) = 2.13
    ratio = risk_reward("open_long", Decimal("29.40"), None, Decimal("27.00"), Decimal("34.50"))

    assert ratio == Decimal("2.13")


@pytest.mark.parametrize(
    ("stop", "target"),
    [(None, Decimal("34.50")), (Decimal("27.00"), None), (Decimal("30.00"), Decimal("34.50"))],
)
def test_risk_reward_none_when_prices_missing_or_risk_not_positive(
    stop: Decimal | None, target: Decimal | None
) -> None:
    assert risk_reward("open_long", Decimal("29.40"), Decimal("30.30"), stop, target) is None


# ---------------------------------------------------------------- validate_advice


def test_validate_advice_keeps_a_well_formed_reply() -> None:
    decision = validate_advice(_reply(), has_position=False, news_count=1)

    assert decision.action == "open_long"
    assert decision.confidence == Decimal("0.62")
    assert decision.entry_low == Decimal("29.4")
    assert decision.entry_high == Decimal("30.3")
    assert decision.stop_price == Decimal("27.0")
    assert decision.target_price == Decimal("34.5")
    assert decision.sentiment == "bullish"
    assert decision.sentiment_score == Decimal("0.35")
    assert decision.news_refs == (1,)
    assert decision.warnings == ()


def test_validate_advice_raises_on_unparseable_reply() -> None:
    """解析失败必须失败，不能降级成「观望」——那是用编造的结论掩盖故障。"""

    with pytest.raises(UpstreamError, match="不是合法的 JSON 对象"):
        validate_advice("这不是 JSON", has_position=False, news_count=0)


def test_validate_advice_degrades_unknown_action() -> None:
    decision = validate_advice(_reply(action="moon"), has_position=False, news_count=1)

    assert decision.action == "hold"
    assert "invalid_action" in decision.warnings


def test_validate_advice_degrades_open_long_when_position_exists() -> None:
    """有仓时给「开多」等于让用户再开一个仓：降级为观望并留下证据。"""

    decision = validate_advice(_reply(action="open_long"), has_position=True, news_count=1)

    assert decision.action == "hold"
    assert "position_context_ignored" in decision.warnings


@pytest.mark.parametrize("action", ["add", "reduce", "close", "hold"])
def test_validate_advice_keeps_position_actions_when_position_exists(action: str) -> None:
    decision = validate_advice(_reply(action=action), has_position=True, news_count=1)

    assert decision.action == action
    assert "position_context_ignored" not in decision.warnings


def test_validate_advice_clamps_confidence() -> None:
    decision = validate_advice(_reply(confidence=1.8), has_position=False, news_count=1)

    assert decision.confidence == Decimal("1.0")
    assert "clamped_confidence" in decision.warnings


def test_validate_advice_drops_inverted_entry_range() -> None:
    decision = validate_advice(
        _reply(entry_low=31, entry_high=29), has_position=False, news_count=1
    )

    assert decision.entry_low is None
    assert decision.entry_high is None
    assert "invalid_entry_range" in decision.warnings


def test_validate_advice_blanks_sentiment_without_news() -> None:
    """没有新闻时情绪必须是 `null`：不许让模型凭空推断。"""

    decision = validate_advice(_reply(), has_position=False, news_count=0)

    assert decision.sentiment is None
    assert decision.sentiment_score is None
    assert decision.news_refs == ()


def test_validate_advice_filters_out_of_range_news_refs() -> None:
    decision = validate_advice(_reply(news_refs=[1, 3, 2, 2]), has_position=False, news_count=2)

    assert decision.news_refs == (1, 2)
    assert "invalid_news_refs" in decision.warnings


def test_validate_advice_truncates_long_reasons() -> None:
    decision = validate_advice(_reply(reasons=["x" * 300]), has_position=False, news_count=1)

    assert len(decision.reasons[0]) == 200
    assert "truncated_reasons" in decision.warnings
