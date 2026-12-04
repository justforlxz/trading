"""Prompt 构造：前视隔离、确定性、变量白名单、契约自动追加与行情表根数。

全部是纯函数用例：直接构造 `Bar` 与值对象，不碰数据库、不发网络请求。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.agent import (
    DEFAULT_TEMPLATE,
    VARIABLE_NAMES,
    InstrumentMeta,
    PositionContext,
    RiskConventions,
    build_variables,
    normalize_template,
    placeholders,
    prompt_hash,
    render_template,
)
from app.core import Bar, InvariantViolation, Timeframe
from app.core import ValidationError as CoreValidationError

START = datetime(2026, 9, 1, 16, 0, tzinfo=UTC)
DAY = timedelta(days=1)
#: 独占哨兵：只在「未来那根」上出现，提示词里搜到它就说明前视隔离失效。
SENTINEL = Decimal("999999")

META = InstrumentMeta(
    inst_id="BTC-USDT",
    display_symbol="BTC-USDT",
    inst_type="SPOT",
    bar="1d",
    quote_ccy="USDT",
)
POSITION = PositionContext(side="flat", qty=Decimal(0), equity=Decimal("10000"))
CONVENTIONS = RiskConventions()


def _bar(
    open_time: datetime,
    *,
    close: Decimal = Decimal("100"),
    high: Decimal | None = None,
    low: Decimal | None = None,
    volume: Decimal = Decimal("10"),
) -> Bar:
    return Bar(
        inst_id="BTC-USDT",
        timeframe=Timeframe.parse("1d"),
        open_time=open_time,
        open=close,
        high=high if high is not None else close,
        low=low if low is not None else close,
        close=close,
        volume=volume,
        confirm=True,
        source="okx_spot",
    )


def _bars(count: int, *, start: datetime = START) -> list[Bar]:
    """`count` 根日线：收盘价逐根递增，指标才有非零值可断言。"""

    return [
        _bar(start + DAY * index, close=Decimal(100 + index), volume=Decimal(10 + index))
        for index in range(count)
    ]


def _variables(bars: list[Bar], *, as_of: datetime, bars_count: int = 60) -> dict[str, str]:
    return build_variables(
        bars,
        meta=META,
        position=POSITION,
        conventions=CONVENTIONS,
        as_of=as_of,
        bars_count=bars_count,
    )


def _rendered(bars: list[Bar], *, as_of: datetime, bars_count: int = 60):
    return render_template(
        DEFAULT_TEMPLATE,
        _variables(bars, as_of=as_of, bars_count=bars_count),
    )


# ---------------------------------------------------------------- 前视隔离


def test_prompt_contains_no_values_from_the_next_bar() -> None:
    """AC1：喂到第 i 根时，第 i+1 根的任何数值都进不了提示词。

    第 i+1 根的收盘价设成独占哨兵 999999；把完整序列（含未来根）交给构造器，
    断言渲染结果里搜不到哨兵，且 `bars_count` 只数截至 `as_of` 的根。
    """

    history = _bars(60)
    future = _bar(history[-1].open_time + DAY, close=SENTINEL, high=SENTINEL, low=SENTINEL)
    as_of = history[-1].open_time

    variables = _variables([*history, future], as_of=as_of)
    rendered = _rendered([*history, future], as_of=as_of)

    assert "999999" not in rendered.system + rendered.user
    assert variables["bars_count"] == "60"
    # 最新一行就是 as_of 那根，不是未来那根。
    assert variables["bars_table"].splitlines()[-1].startswith("2026-10-30 16:00")


# ---------------------------------------------------------------- 确定性


def test_same_input_yields_same_prompt_hash() -> None:
    """AC2：同一输入两次构造，hash 相同；改一根收盘价 0.01 后 hash 变化。"""

    bars = _bars(60)
    as_of = bars[-1].open_time
    first = prompt_hash(_rendered(bars, as_of=as_of))
    second = prompt_hash(_rendered(bars, as_of=as_of))
    assert first == second

    changed = list(bars)
    changed[-1] = _bar(changed[-1].open_time, close=changed[-1].close + Decimal("0.01"))
    mutated = prompt_hash(_rendered(changed, as_of=as_of))
    assert mutated != first


def test_prompt_hash_covers_rendered_text_not_template() -> None:
    """AC10（纯函数侧）：只改模板正文、数据不动，hash 也会变。"""

    bars = _bars(60)
    as_of = bars[-1].open_time
    variables = _variables(bars, as_of=as_of)
    base = prompt_hash(render_template(DEFAULT_TEMPLATE, variables))

    edited = replace(DEFAULT_TEMPLATE, user=DEFAULT_TEMPLATE.user + "\n请保持谨慎。")
    assert prompt_hash(render_template(edited, variables)) != base


def test_decimal_formatting_has_no_float_artifacts() -> None:
    """涨跌幅按定点格式化：0.1 相对 0.3 是 -66.67，不会冒出浮点尾数。"""

    bars = [
        _bar(START, close=Decimal("0.3")),
        _bar(START + DAY, close=Decimal("0.1")),
    ]
    variables = _variables(bars, as_of=bars[-1].open_time, bars_count=10)
    assert variables["change_pct"] == "-66.67"


# ---------------------------------------------------------------- 模板规则


def test_contract_is_appended_when_template_omits_it() -> None:
    """AC7：模板漏写 `{{contract}}`，渲染后自动追加到 user 末尾。"""

    template = replace(DEFAULT_TEMPLATE, user="标的 {{inst_id}}，周期 {{bar}}。")
    rendered = render_template(template, _variables(_bars(60), as_of=START))

    assert "contract" in rendered.variables_used
    assert rendered.user.startswith("标的 BTC-USDT，周期 1d。")
    assert rendered.user.endswith("方向矛盾的价位会被丢弃。")
    assert "输出契约" in rendered.user


def test_stop_and_take_profit_conventions_are_in_the_prompt() -> None:
    """AC5：提示词里能看到 1.0×ATR / 2.0×ATR 的默认建议文本。"""

    rendered = _rendered(_bars(60), as_of=_bars(60)[-1].open_time)

    assert "建议止损 1.0×ATR20" in rendered.user
    assert "止盈 2.0×ATR20" in rendered.user
    assert "1:2 盈亏比" in rendered.user


def test_bars_table_has_exactly_the_configured_rows() -> None:
    """AC8：`{{bars_table}}` 配成 20 根时恰好 20 行，最新一行是 as_of 那根。"""

    bars = _bars(60)
    as_of = bars[-1].open_time
    variables = _variables(bars, as_of=as_of, bars_count=20)
    rows = variables["bars_table"].splitlines()

    assert len(rows) == 20
    assert rows[-1].startswith("2026-10-30 16:00")
    assert rows[0].startswith("2026-10-11 16:00")
    # 渲染后的文本里，行情块也正好是这 20 行（变量块原样进入 user）。
    rendered = _rendered(bars, as_of=as_of, bars_count=20)
    assert variables["bars_table"] in rendered.user
    assert rendered.user.count("2026-10-30 16:00") == 1


def test_unknown_variable_is_rejected_when_saving() -> None:
    """AC6（纯函数侧）：未定义的变量在保存时就报错，并指出变量名。"""

    with pytest.raises(CoreValidationError) as excinfo:
        normalize_template(
            template_id="t1",
            name="默认",
            system="你是量化交易助手。",
            user="标的 {{不存在的变量}}，周期 {{bar}}。",
        )

    assert "不存在的变量" in str(excinfo.value)


def test_empty_template_body_is_rejected() -> None:
    with pytest.raises(CoreValidationError):
        normalize_template(template_id="t1", name="", system="", user="   ")


def test_placeholder_names_cover_whitelist() -> None:
    """白名单是唯一真源：默认模板只用了白名单里的变量。"""

    assert placeholders(DEFAULT_TEMPLATE.system) <= VARIABLE_NAMES
    assert placeholders(DEFAULT_TEMPLATE.user) <= VARIABLE_NAMES
    expected = frozenset(
        {
            "inst_id",
            "display_symbol",
            "inst_type",
            "bar",
            "quote_ccy",
            "as_of",
            "last_open",
            "last_high",
            "last_low",
            "last_close",
            "last_volume",
            "change_pct",
            "bars_table",
            "bars_count",
            "atr20",
            "atr_pct",
            "ma20",
            "ma60",
            "rsi14",
            "macd",
            "boll_upper",
            "boll_lower",
            "position_side",
            "position_qty",
            "avg_cost",
            "unrealized_pnl",
            "equity",
            "max_weight",
            "default_stop_mult",
            "default_tp_mult",
            "contract",
        }
    )
    assert expected == VARIABLE_NAMES


def test_variables_are_all_strings_and_indicators_have_values() -> None:
    """变量值全部是字符串；60 根日线足够让 MA60 与 MACD 有值。"""

    bars = _bars(80)
    variables = _variables(bars, as_of=bars[-1].open_time)

    assert all(isinstance(value, str) for value in variables.values())
    assert variables["ma60"] != "--"
    assert variables["rsi14"] != "--"
    assert variables["macd"] != "--"
    assert variables["atr20"] != "--"


def test_short_history_leaves_indicators_blank_instead_of_zero() -> None:
    """K 线不足时指标显示缺值短横，不伪造 0。"""

    bars = _bars(5)
    variables = _variables(bars, as_of=bars[-1].open_time)
    assert variables["ma60"] == "--"
    assert variables["bars_count"] == "5"


def test_render_requires_every_used_variable() -> None:
    """渲染缺变量是构造方的 bug，直接抛不变量错误，不静默填空。"""

    with pytest.raises(InvariantViolation) as excinfo:
        render_template(DEFAULT_TEMPLATE, {"inst_id": "BTC-USDT"})
    assert "缺少变量值" in str(excinfo.value)
