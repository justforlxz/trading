"""自选异动规则的纯判定：文档校验、覆盖语义、阈值换算、判定窗口与幅度。

全部是「已知答案」用例：窗口、幅度、阈值都按手算值断言，不比较两份实现。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.alerts.notify_rules import (
    NOTIFY_CHANNELS,
    NOTIFY_PERIODS,
    closed_windows,
    metric_pct,
    normalize_document,
    period_state,
    resolved_rules,
    threshold_pct,
    trigger_candidate,
)
from app.alerts.rules import atr_pct
from app.core import Bar, Timeframe, ValidationError

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)

TEMPLATE = {
    "id": "t1",
    "kind": "change_pct",
    "period": "5m",
    "direction": "both",
    "threshold_mode": "atr",
    "atr_multiple": "1.5",
    "absolute": None,
    "channels": ["telegram", "browser"],
    "cooldown_minutes": 10,
    "enabled": True,
}


def _document(**overrides: object) -> dict[str, object]:
    document: dict[str, object] = {
        "auto_threshold": True,
        "atr_period": 20,
        "atr_multiple": "1.5",
        "templates": [dict(TEMPLATE)],
        "overrides": {},
    }
    document.update(overrides)
    return document


def _bar(
    bar: str,
    open_time: datetime,
    *,
    open_: str,
    high: str,
    low: str,
    close: str,
    confirm: bool = True,
    inst_id: str = "AAPL-USDT-SWAP",
) -> Bar:
    return Bar(
        inst_id=inst_id,
        timeframe=Timeframe.parse(bar),
        open_time=open_time,
        open=Decimal(open_),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal("1"),
        confirm=confirm,
        source="okx",
    )


def _five_minutes(index: int, *, open_: str, close: str) -> Bar:
    start = datetime(2026, 12, 1, 11, 0, tzinfo=UTC) + timedelta(minutes=5 * index)
    high = max(Decimal(open_), Decimal(close))
    low = min(Decimal(open_), Decimal(close))
    return _bar("5m", start, open_=open_, high=str(high), low=str(low), close=close)


# --- 文档校验 ---------------------------------------------------------------


def test_a_valid_document_round_trips_through_normalization() -> None:
    """合法文档原样读回：模板补齐的键与提交的键一致，覆盖只保留给出的键。"""

    document = normalize_document(_document())

    assert document == {
        "auto_threshold": True,
        "atr_period": 20,
        "atr_multiple": "1.5",
        "templates": [dict(TEMPLATE)],
        "overrides": {},
    }


def test_an_unknown_period_names_the_item() -> None:
    """非法周期报出是哪一项，并列出允许值——这正是 400 里给用户看的那句话。"""

    document = _document(templates=[{**TEMPLATE, "period": "10m"}])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    message = str(failure.value)
    assert "templates[0].period" in message
    assert "10m" in message
    assert "5m" in message


def test_a_negative_multiple_is_rejected() -> None:
    with pytest.raises(ValidationError) as failure:
        normalize_document(_document(templates=[{**TEMPLATE, "atr_multiple": "-1.5"}]))

    assert "templates[0].atr_multiple" in str(failure.value)


def test_an_unknown_template_id_in_an_override_is_rejected() -> None:
    document = _document(overrides={"ASTS-USDT-SWAP": [{"template_id": "t9", "absolute": "3"}]})

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "overrides[ASTS-USDT-SWAP][0].template_id" in str(failure.value)


def test_an_unknown_override_key_is_rejected() -> None:
    """覆盖只允许替换模板里存在的键；拼错的键不能静默存进去。"""

    document = _document(overrides={"ASTS-USDT-SWAP": [{"template_id": "t1", "treshold": "3"}]})

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "treshold" in str(failure.value)


def test_an_override_value_cannot_be_null() -> None:
    """`null` 会让「继承」与「清空」分不清，因此要恢复继承就删掉这个键。"""

    document = _document(overrides={"ASTS-USDT-SWAP": [{"template_id": "t1", "absolute": None}]})

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "不能为 null" in str(failure.value)


def test_an_absolute_threshold_requires_a_percentage() -> None:
    document = _document(templates=[{**TEMPLATE, "threshold_mode": "absolute"}])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "templates[0].absolute" in str(failure.value)


def test_channels_must_come_from_the_registry() -> None:
    document = _document(templates=[{**TEMPLATE, "channels": ["email"]}])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "templates[0].channels" in str(failure.value)


@pytest.mark.parametrize("value", ["1e30", "123456789012345678901234567890", "10001"])
def test_an_absurd_absolute_threshold_is_rejected(value: str) -> None:
    """阈值上限：`Decimal` 默认 28 位精度下 `quantize` 会抛异常，一个「正数」就能把
    状态接口与提醒扫描一起打成 500，而且存进去就再也改不回来。"""

    document = _document(templates=[{**TEMPLATE, "threshold_mode": "absolute", "absolute": value}])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "templates[0].absolute" in str(failure.value)
    assert "不能超过" in str(failure.value)


def test_an_absurd_atr_multiple_is_rejected() -> None:
    document = _document(templates=[{**TEMPLATE, "atr_multiple": "1e30"}])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "templates[0].atr_multiple" in str(failure.value)


def test_overrides_are_bounded() -> None:
    """覆盖整份存进设置文档并逐条回显，不设上限时一份请求就能把它撑成几兆。"""

    document = _document(
        overrides={
            f"SYM{index}-USDT-SWAP": [{"template_id": "t1", "absolute": "3"}] for index in range(51)
        }
    )

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "overrides" in str(failure.value)
    assert "50" in str(failure.value)


def test_duplicate_template_ids_are_rejected() -> None:
    document = _document(templates=[dict(TEMPLATE), dict(TEMPLATE)])

    with pytest.raises(ValidationError) as failure:
        normalize_document(document)

    assert "模板标识重复" in str(failure.value)


def test_the_period_whitelist_has_no_30m() -> None:
    """`30m` 不在周期枚举里（上游映射与 `_BAR_SECONDS` 都没有它），因此不可选。"""

    assert "30m" not in NOTIFY_PERIODS
    assert set(NOTIFY_CHANNELS) == {"browser", "telegram", "webhook"}


# --- 覆盖语义 ---------------------------------------------------------------


def test_an_override_replaces_only_the_keys_it_gives() -> None:
    """AC4：覆盖阈值后，周期仍是模板的 `5m`、渠道仍是模板值。"""

    document = normalize_document(
        _document(
            overrides={
                "ASTS-USDT-SWAP": [
                    {"template_id": "t1", "threshold_mode": "absolute", "absolute": "3.0"}
                ]
            }
        )
    )

    rule = resolved_rules(document, "ASTS-USDT-SWAP")[0]

    assert rule.threshold_mode == "absolute"
    assert rule.absolute == Decimal("3.0")
    assert rule.period == "5m"
    assert rule.channels == ("telegram", "browser")
    assert rule.source == "override"
    assert rule.overridden == ("threshold_mode", "absolute")


def test_deleting_the_override_restores_the_template_values() -> None:
    override = {"ASTS-USDT-SWAP": [{"template_id": "t1", "absolute": "3.0"}]}
    with_override = normalize_document(_document(overrides=override))
    without = normalize_document(_document())

    overridden = resolved_rules(with_override, "ASTS-USDT-SWAP")[0]
    restored = resolved_rules(without, "ASTS-USDT-SWAP")[0]

    assert overridden.absolute == Decimal("3.0")
    assert restored.absolute is None
    assert restored.source == "inherit"
    assert restored.overridden == ()
    assert threshold_pct(restored, Decimal("9.41")) == Decimal("1.5") * Decimal("9.41")


def test_a_template_applies_to_every_symbol() -> None:
    document = normalize_document(_document())

    for symbol in ("AAPL-USDT-SWAP", "ASTS-USDT-SWAP"):
        assert resolved_rules(document, symbol)[0].template_id == "t1"


def test_a_disabled_template_override_enables_one_symbol_only() -> None:
    """「只在某标的上加规则」= 模板暂停 + 该标的覆盖 `enabled=true`。"""

    document = normalize_document(
        _document(
            templates=[{**TEMPLATE, "enabled": False}],
            overrides={"ASTS-USDT-SWAP": [{"template_id": "t1", "enabled": True}]},
        )
    )

    assert resolved_rules(document, "ASTS-USDT-SWAP")[0].enabled is True
    assert resolved_rules(document, "AAPL-USDT-SWAP")[0].enabled is False


# --- ATR 换算 ---------------------------------------------------------------


def _daily_series(
    count: int, *, close: str = "100", high: str = "101", low: str = "99"
) -> list[Bar]:
    start = datetime(2026, 10, 1, tzinfo=UTC)
    return [
        _bar("1d", start + timedelta(days=index), open_=close, high=high, low=low, close=close)
        for index in range(count)
    ]


def test_atr_threshold_is_multiple_times_the_atr_ratio() -> None:
    """手算：每根日线 TR = 101-99 = 2，收盘 100，ATR2 占比 2%，1.5 倍即 3%。"""

    activity = atr_pct(_daily_series(4), 2)
    assert activity == Decimal("2")

    rule = resolved_rules(normalize_document(_document()), "AAPL-USDT-SWAP")[0]

    assert threshold_pct(rule, activity) == Decimal("3")


def test_a_symbol_without_daily_bars_has_no_atr_threshold() -> None:
    """AC3：没有日线就没有自动阈值，返回 `None`，不拿别的周期凑。"""

    rule = resolved_rules(normalize_document(_document()), "MSFT-USDT-SWAP")[0]

    assert atr_pct([], 20) is None
    assert threshold_pct(rule, None) is None


def test_the_auto_threshold_switch_stops_atr_rules_only() -> None:
    """关掉自动阈值：`atr` 模式的规则判不了，`absolute` 模式照旧。"""

    document = normalize_document(
        _document(
            auto_threshold=False,
            templates=[
                dict(TEMPLATE),
                {
                    **TEMPLATE,
                    "id": "t2",
                    "threshold_mode": "absolute",
                    "absolute": "3",
                },
            ],
        )
    )
    atr_rule, absolute_rule = resolved_rules(document, "AAPL-USDT-SWAP")

    assert threshold_pct(atr_rule, Decimal("9.41"), auto_threshold=False) is None
    assert threshold_pct(absolute_rule, Decimal("9.41"), auto_threshold=False) == Decimal("3")
    # 开关打开时 atr 规则照常换算。
    assert threshold_pct(atr_rule, Decimal("9.41"), auto_threshold=True) == Decimal(
        "1.5"
    ) * Decimal("9.41")


def test_an_absolute_threshold_needs_no_atr() -> None:
    document = normalize_document(
        _document(templates=[{**TEMPLATE, "threshold_mode": "absolute", "absolute": "3"}])
    )

    rule = resolved_rules(document, "MSFT-USDT-SWAP")[0]

    assert threshold_pct(rule, None) == Decimal("3")


# --- 判定窗口 ---------------------------------------------------------------


def test_an_unclosed_bar_is_not_a_window() -> None:
    """AC6：还没收盘的那根不进判定窗口。"""

    bars = [_five_minutes(0, open_="100", close="110")]

    assert closed_windows("5m", bars, now=datetime(2026, 12, 1, 11, 2, tzinfo=UTC)) == []
    assert len(closed_windows("5m", bars, now=datetime(2026, 12, 1, 11, 5, tzinfo=UTC))) == 1


def test_the_window_carries_its_own_start_and_end() -> None:
    bars = [_five_minutes(0, open_="100", close="110")]

    window = closed_windows("5m", bars, now=NOW)[0]

    assert window.start == datetime(2026, 12, 1, 11, 0, tzinfo=UTC)
    assert window.end == datetime(2026, 12, 1, 11, 5, tzinfo=UTC)
    assert metric_pct(window, "change_pct") == Decimal("10")


def test_amplitude_uses_the_high_low_range() -> None:
    bars = [
        _bar(
            "5m",
            datetime(2026, 12, 1, 11, 0, tzinfo=UTC),
            open_="100",
            high="104",
            low="98",
            close="101",
        )
    ]

    window = closed_windows("5m", bars, now=NOW)[0]

    assert metric_pct(window, "amplitude") == Decimal("6")


def test_four_contiguous_hourly_bars_make_one_4h_window() -> None:
    """`4h` 读 `1h` 序列：四根首尾相接的 1h 合成一根，幅度按合成后的开高低收算。"""

    start = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    bars = [
        _bar("1h", start + timedelta(hours=index), open_="100", high="102", low="99", close="101")
        for index in range(4)
    ]

    windows = closed_windows("4h", bars, now=NOW)

    assert len(windows) == 1
    window = windows[0]
    assert window.start == start
    assert window.end == start + timedelta(hours=4)
    assert (window.open, window.high, window.low, window.close) == (
        Decimal("100"),
        Decimal("102"),
        Decimal("99"),
        Decimal("101"),
    )


def test_a_gap_in_the_hourly_series_breaks_the_4h_window() -> None:
    """缺一根就不合成：用补出来的空档当窗口等于凭空造一根 4h K 线。"""

    start = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    bars = [
        _bar("1h", start + timedelta(hours=index), open_="100", high="102", low="99", close="101")
        for index in (0, 1, 3)
    ]

    assert closed_windows("4h", bars, now=NOW) == []


def test_period_state_reports_waiting_close_then_stale() -> None:
    bars = [_five_minutes(0, open_="100", close="101")]

    inside = period_state("5m", bars, now=datetime(2026, 12, 1, 11, 6, tzinfo=UTC))
    # 落后一根属于「上游刚收盘、同步还没写上」，仍算等待收盘；落后两根才是断流。
    catching_up = period_state("5m", bars, now=datetime(2026, 12, 1, 11, 12, tzinfo=UTC))
    overdue = period_state("5m", bars, now=datetime(2026, 12, 1, 11, 16, tzinfo=UTC))
    empty = period_state("5m", [], now=NOW)

    assert inside.state == "waiting_close"
    assert inside.next_close_at == datetime(2026, 12, 1, 11, 10, tzinfo=UTC)
    assert catching_up.state == "waiting_close"
    assert overdue.state == "stale"
    assert empty.state == "no_data"


# --- 触发判定 ---------------------------------------------------------------


def _candidate(*, threshold: str, direction: str = "both", kind: str = "change_pct"):
    document = normalize_document(
        _document(
            templates=[
                {
                    **TEMPLATE,
                    "kind": kind,
                    "direction": direction,
                    "threshold_mode": "absolute",
                    "absolute": threshold,
                }
            ]
        )
    )
    rule = resolved_rules(document, "AAPL-USDT-SWAP")[0]
    window = closed_windows("5m", [_five_minutes(0, open_="100", close="110")], now=NOW)[0]
    return (
        rule,
        window,
        trigger_candidate("AAPL-USDT-SWAP", rule, window, Decimal(threshold), moment=NOW),
    )


def test_a_crossing_threshold_produces_a_candidate_with_the_window_in_the_payload() -> None:
    """AC5 的载荷要求：窗口起止时间与幅度都在 `payload` 里。"""

    _, window, candidate = _candidate(threshold="3")

    assert candidate is not None
    assert candidate.type == "watchlist"
    assert candidate.instrument_id == "AAPL-USDT-SWAP"
    assert candidate.rule_id == "watchlist_rule_t1"
    assert candidate.payload["window_start"] == "2026-12-01T11:00:00Z"
    assert candidate.payload["window_end"] == "2026-12-01T11:05:00Z"
    assert candidate.payload["metric_pct"] == "10.00"
    assert candidate.payload["channels"] == ["telegram", "browser"]
    assert candidate.dedup_key.endswith(window.start.isoformat() + "|up")


def test_a_small_move_stays_below_the_threshold() -> None:
    _, _, candidate = _candidate(threshold="11")

    assert candidate is None


def test_direction_filters_only_upward_moves_out() -> None:
    assert _candidate(threshold="3", direction="up")[2] is not None
    assert _candidate(threshold="3", direction="down")[2] is None


def test_amplitude_ignores_direction() -> None:
    """振幅没有正负，套上「仅下跌」会把它永远挡掉，因此方向对振幅不生效。"""

    _rule, window, candidate = _candidate(threshold="3", direction="down", kind="amplitude")

    assert metric_pct(window, "amplitude") == Decimal("10")
    assert candidate is not None
