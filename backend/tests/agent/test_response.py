"""响应校验：六条降级规则各一条用例，外加 PL 实测过的真实返回。

断言只落在结构化结果上（action / weight / 价位 / warnings / response_status），
不靠字符串搜索；每条规则单独可红，某一条退化成整体失败时能立刻看出来。
"""

from __future__ import annotations

from decimal import Decimal

from app.agent import AgentDecision, validate_response

#: PL 在真实端点上实测到的字段形状（MKACG-1040 的连通性记录）。
REAL_RESPONSE = (
    '{"action":"buy","weight":0.5,"target_price":110.0,"stop_price":99.5,'
    '"confidence":0.65,"reason":"价格站上 MA20 且动量转强，轻仓做多、严格止损"}'
)
LAST_PRICE = Decimal("100")


def test_parse_failure_degrades_to_hold_and_keeps_raw() -> None:
    """规则一：JSON 解析失败 → 降级 hold，记 parse_error，原文保留。"""

    raw = '{"action": "buy", "weight": 0.5'  # 缺右括号
    decision = validate_response(raw)

    assert isinstance(decision, AgentDecision)
    assert decision.action == "hold"
    assert decision.weight == 0
    assert decision.response_status == "parse_error"
    assert decision.warnings == ("parse_error",)
    assert decision.raw == raw


def test_non_json_number_is_also_a_parse_error() -> None:
    """不是对象（数组 / 数字 / 空串）同样走 parse_error，不抛异常。"""

    for raw in ("", "[]", "42"):
        decision = validate_response(raw)
        assert decision.action == "hold"
        assert decision.response_status == "parse_error"


def test_action_outside_whitelist_degrades_to_hold() -> None:
    """规则二：`action` 不在白名单 → 降级 hold，记 invalid_action。"""

    decision = validate_response(
        '{"action":"long","weight":0.5,"target_price":110,"stop_price":99.5,'
        '"confidence":0.6,"reason":"做多"}',
        last_price=LAST_PRICE,
    )

    assert decision.action == "hold"
    assert decision.response_status == "invalid_action"
    assert "invalid_action" in decision.warnings


def test_action_is_case_insensitive() -> None:
    decision = validate_response(
        '{"action":"BUY","weight":0.5,"target_price":110,"stop_price":99.5,'
        '"confidence":0.6,"reason":"做多"}',
        last_price=LAST_PRICE,
    )
    assert decision.action == "buy"
    assert decision.response_status == "ok"


def test_weight_out_of_range_is_clamped() -> None:
    """规则三：`weight` 越界 → 截断到 [0,1]，记 clamped_weight。"""

    high = validate_response(
        '{"action":"buy","weight":1.5,"confidence":0.5,"reason":"重仓"}',
        last_price=LAST_PRICE,
    )
    low = validate_response(
        '{"action":"buy","weight":-0.2,"confidence":0.5,"reason":"反向"}',
        last_price=LAST_PRICE,
    )

    assert high.weight == Decimal("1")
    assert "clamped_weight" in high.warnings
    assert low.weight == Decimal("0")
    assert "clamped_weight" in low.warnings


def test_levels_contradicting_direction_are_dropped_but_action_survives() -> None:
    """规则四：价位与方向矛盾 → 两个价位全部丢弃，action 保留。"""

    decision = validate_response(
        '{"action":"buy","weight":0.5,"target_price":95,"stop_price":90,'
        '"confidence":0.6,"reason":"做多却把目标价写在进场价下方"}',
        last_price=LAST_PRICE,
    )

    assert decision.action == "buy"
    assert decision.target_price is None
    assert decision.stop_price is None
    assert decision.response_status == "ok"
    assert "invalid_levels" in decision.warnings


def test_sell_levels_follow_the_mirrored_order() -> None:
    """卖方向：目标价 < 进场价 < 止损价才算一致。"""

    consistent = validate_response(
        '{"action":"sell","weight":0.4,"target_price":90,"stop_price":105,'
        '"confidence":0.6,"reason":"做空"}',
        last_price=LAST_PRICE,
    )
    assert consistent.target_price == Decimal("90")
    assert consistent.stop_price == Decimal("105")
    assert consistent.warnings == ()

    swapped = validate_response(
        '{"action":"sell","weight":0.4,"target_price":105,"stop_price":90,'
        '"confidence":0.6,"reason":"做空但价位反了"}',
        last_price=LAST_PRICE,
    )
    assert swapped.target_price is None
    assert swapped.stop_price is None
    assert "invalid_levels" in swapped.warnings


def test_overlong_reason_is_truncated_to_200() -> None:
    """规则五：`reason` 超长 → 截断到 200 字，记 truncated_reason。"""

    reason = "字" * 300
    decision = validate_response(
        '{"action":"hold","weight":0,"confidence":0.5,"reason":"' + reason + '"}'
    )

    assert len(decision.reason) == 200
    assert decision.reason == "字" * 200
    assert "truncated_reason" in decision.warnings


def test_missing_fields_fall_back_one_by_one() -> None:
    """规则六：缺字段逐项给默认值，不整体失败。"""

    decision = validate_response('{"action":"buy"}', last_price=LAST_PRICE)

    assert decision.action == "buy"
    assert decision.weight == 0
    assert decision.confidence is None
    assert decision.reason == ""
    assert decision.response_status == "ok"
    assert set(decision.warnings) == {
        "missing_weight",
        "missing_confidence",
        "missing_reason",
    }


def test_real_response_passes_without_warnings() -> None:
    """AC4：PL 实测过的真实返回跑校验，`warnings` 为空，字段逐项正确。"""

    decision = validate_response(REAL_RESPONSE, last_price=LAST_PRICE)

    assert decision.response_status == "ok"
    assert decision.warnings == ()
    assert decision.action == "buy"
    assert decision.weight == Decimal("0.5")
    assert decision.target_price == Decimal("110")
    assert decision.stop_price == Decimal("99.5")
    assert decision.confidence == Decimal("0.65")
    assert decision.reason.startswith("价格站上 MA20")


def test_hold_keeps_levels_without_direction_check() -> None:
    """观望不动仓，价位原样保留，不按买卖方向判矛盾。"""

    decision = validate_response(
        '{"action":"hold","weight":0,"target_price":90,"stop_price":105,'
        '"confidence":0.4,"reason":"观望"}',
        last_price=LAST_PRICE,
    )

    assert decision.action == "hold"
    assert decision.target_price == Decimal("90")
    assert decision.stop_price == Decimal("105")
    assert decision.warnings == ()
