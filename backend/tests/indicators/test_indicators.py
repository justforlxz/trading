"""内置指标的已知答案与边界用例。"""

from decimal import Decimal

import pytest

from app.indicators import Series, compute

#: 全部内置指标，按注册表列出的顺序（字典序）。
_NAMES = [
    "adx",
    "atr",
    "bollinger",
    "change_24h",
    "close",
    "ema",
    "keltner",
    "macd",
    "rsi",
    "sma",
    "volume",
    "volume_ma",
    "vwap",
]

#: 至少两根 K 线才可能有结果的那部分；收盘价与成交量一根就够，不在其中。
_WARMUP_NAMES = [name for name in _NAMES if name not in {"close", "volume"}]
_TOLERANCE = Decimal("1e-12")


def _values(series: Series, key: str) -> list[Decimal | None]:
    return [point.values[key] for point in series.points]


def _assert_number(actual: Decimal | None, expected: str) -> None:
    assert actual is not None
    assert abs(actual - Decimal(expected)) < _TOLERANCE


def test_sma_is_rolling_close_mean(make_bars) -> None:
    series = compute("sma", make_bars(range(1, 6)), {"period": 3})

    assert _values(series, "sma") == [None, None, Decimal(2), Decimal(3), Decimal(4)]


def test_ema_seeds_with_sma_then_weights(make_bars) -> None:
    series = compute("ema", make_bars(range(1, 6)), {"period": 3})

    assert _values(series, "ema") == [None, None, Decimal(2), Decimal(3), Decimal(4)]


def test_rsi_uses_wilder_smoothing(make_bars) -> None:
    series = compute("rsi", make_bars([1, 2, 1, 2]), {"period": 2})

    assert _values(series, "rsi")[:2] == [None, None]
    _assert_number(_values(series, "rsi")[2], "50")
    _assert_number(_values(series, "rsi")[3], "75")


def test_rsi_without_losses_pins_at_one_hundred(make_bars) -> None:
    series = compute("rsi", make_bars(range(1, 17)), {"period": 14})

    assert _values(series, "rsi")[:14] == [None] * 14
    assert _values(series, "rsi")[14:] == [Decimal(100), Decimal(100)]


def test_rsi_flat_series_has_no_direction(make_bars) -> None:
    series = compute("rsi", make_bars([5] * 16), {"period": 14})

    assert _values(series, "rsi")[14:] == [None, None]


def test_macd_known_lines(make_bars) -> None:
    series = compute("macd", make_bars(range(1, 7)), {"fast": 2, "slow": 3, "signal": 2})

    assert _values(series, "macd")[:2] == [None, None]
    for value in _values(series, "macd")[2:]:
        _assert_number(value, "0.5")

    assert _values(series, "signal")[:3] == [None, None, None]
    for value in _values(series, "signal")[3:]:
        _assert_number(value, "0.5")

    assert _values(series, "hist")[:3] == [None, None, None]
    for value in _values(series, "hist")[3:]:
        _assert_number(value, "0")


def test_atr_uses_true_range_and_wilder_average(make_bars) -> None:
    bars = make_bars(
        [10, 11, 12, 11],
        highs=[11, 12, 14, 13],
        lows=[9, 10, 11, 10],
    )
    series = compute("atr", bars, {"period": 3})

    assert _values(series, "atr")[:2] == [None, None]
    _assert_number(_values(series, "atr")[2], "2.333333333333333333333333333")
    _assert_number(_values(series, "atr")[3], "2.555555555555555555555555556")


def test_keltner_bands_are_the_middle_plus_minus_multiplied_atr(make_bars) -> None:
    """中轨是 EMA，上下轨是中轨加减 mult 倍 ATR；默认高低价上下各 1 时 ATR 恒为 2。"""

    bars = make_bars([1, 2, 3, 4, 5])
    series = compute("keltner", bars, {"period": 3, "atr_period": 3, "mult": 2})

    assert _values(series, "middle") == [None, None, Decimal(2), Decimal(3), Decimal(4)]
    assert _values(series, "upper") == [None, None, Decimal(6), Decimal(7), Decimal(8)]
    assert _values(series, "lower") == [None, None, Decimal(-2), Decimal(-1), Decimal(0)]


def test_keltner_width_is_exactly_the_atr_indicator_column(make_bars) -> None:
    """通道宽度必须等于同一份 ATR 序列乘倍数——另写一份实现就会算出两个值。"""

    bars = make_bars(
        [10, 11, 12, 11, 13, 12],
        highs=[11, 13, 12, 13, 15, 14],
        lows=[9, 10, 11, 9, 11, 10],
    )
    bands = compute("keltner", bars, {"period": 2, "atr_period": 3, "mult": 2.25})
    atr_values = _values(compute("atr", bars, {"period": 3}), "atr")

    width = _values(bands, "upper")
    middle = _values(bands, "middle")
    lower = _values(bands, "lower")
    for upper, center, bottom, atr in zip(width, middle, lower, atr_values, strict=True):
        if atr is None:
            assert upper is None
            assert bottom is None
            continue
        assert upper is not None and center is not None and bottom is not None
        assert abs(upper - center - Decimal("2.25") * atr) < _TOLERANCE
        assert abs(center - bottom - Decimal("2.25") * atr) < _TOLERANCE


def test_keltner_ma_mode_switches_the_middle_line(make_bars) -> None:
    """`ma_mode=sma` 时中轨是简单均线；两种模式的最后一根必须不同。"""

    bars = make_bars([1, 2, 3, 4, 10])
    params = {"period": 3, "atr_period": 3, "mult": 1}
    exponential = compute("keltner", bars, {**params, "ma_mode": "ema"})
    simple = compute("keltner", bars, {**params, "ma_mode": "sma"})

    assert _values(exponential, "middle")[4] == Decimal("6.5")
    _assert_number(_values(simple, "middle")[4], "5.666666666666666666666666667")
    assert _values(exponential, "upper")[4] != _values(simple, "upper")[4]


def test_adx_wilder_smoothing_known_values(make_bars) -> None:
    """period=2 的手算值：先 Wilder 平滑 TR/±DM 得到 ±DI，再由 DX 平滑出 ADX。

    手算依据（测试外独立 Fraction 实现复算）：
    周期内 smTR=5、sm+DM=2、sm-DM=1 → +DI=40、-DI=20、DX=33.333…；
    下一根 smTR=5.5、sm+DM=3、sm-DM=0.5 → +DI=54.545…、-DI=9.090…、DX=71.428…；
    再下一根 smTR=5.75、sm+DM=1.5、sm-DM=1.25 → +DI=26.086…、-DI=21.739…、DX=9.090…；
    ADX 首值取前两根 DX 的算术平均 52.380…，之后按 Wilder 递推得 30.735…
    """

    bars = make_bars(
        [9, 11, 10, 12, 11],
        highs=[10, 12, 11, 13, 12],
        lows=[8, 10, 9, 10, 9],
    )
    series = compute("adx", bars, {"period": 2})

    plus = _values(series, "plus_di")
    minus = _values(series, "minus_di")
    adx = _values(series, "adx")

    assert plus[:2] == [None, None]
    assert minus[:2] == [None, None]
    assert adx[:3] == [None, None, None]

    _assert_number(plus[2], "40")
    _assert_number(minus[2], "20")
    _assert_number(plus[3], "54.54545454545454545454545455")
    _assert_number(minus[3], "9.090909090909090909090909091")
    _assert_number(plus[4], "26.08695652173913043478260870")
    _assert_number(minus[4], "21.73913043478260869565217391")
    _assert_number(adx[3], "52.38095238095238095238095238")
    _assert_number(adx[4], "30.73593073593073593073593074")


def test_adx_stays_within_zero_and_one_hundred(make_bars) -> None:
    """ADX 与 ±DI 都是百分比：无论走势单边还是来回都能落在 0~100。"""

    zigzag = make_bars([10 if index % 2 == 0 else 20 for index in range(60)])
    trending = make_bars(range(1, 61))

    for bars in (zigzag, trending):
        series = compute("adx", bars, {"period": 14})
        for column in ("adx", "plus_di", "minus_di"):
            for value in _values(series, column):
                if value is None:
                    continue
                assert Decimal(0) <= value <= Decimal(100)


def test_adx_flat_market_has_no_direction(make_bars) -> None:
    """高低点完全不动时没有方向变动，±DI 与 ADX 都是 0，而不是未定义。"""

    series = compute("adx", make_bars([10] * 40), {"period": 14})

    assert _values(series, "plus_di")[14:] == [Decimal(0)] * 26
    assert _values(series, "minus_di")[14:] == [Decimal(0)] * 26
    assert _values(series, "adx")[27:] == [Decimal(0)] * 13


def test_adx_needs_two_smoothing_windows(make_bars) -> None:
    """DI 在第一个平滑窗口后成形，ADX 还要再平滑一次，因此 2×period 根之前没有 ADX。"""

    bars = make_bars(range(1, 31))

    # 27 根连 DI 都没成形，注册表按「K 线不足」返回空序列而不是半截结果。
    assert compute("adx", bars[:27], {"period": 14}).points == ()
    assert _values(compute("adx", bars[:28], {"period": 14}), "adx")[:27] == [None] * 27
    assert _values(compute("adx", bars[:28], {"period": 14}), "adx")[27] is not None


def test_bollinger_bands_use_population_std(make_bars) -> None:
    series = compute("bollinger", make_bars(range(1, 6)), {"period": 3, "num_std": 2})

    assert _values(series, "middle") == [None, None, Decimal(2), Decimal(3), Decimal(4)]
    assert _values(series, "upper")[:2] == [None, None]
    assert _values(series, "lower")[:2] == [None, None]
    _assert_number(_values(series, "upper")[2], "3.632993161855452065464856050")
    _assert_number(_values(series, "lower")[2], "0.367006838144547934535143950")


def test_vwap_weights_typical_price_by_volume(make_bars) -> None:
    bars = make_bars([10, 20], highs=[11, 22], lows=[9, 18], volumes=[1, 3])
    series = compute("vwap", bars, {"period": 2})

    assert _values(series, "vwap")[0] is None
    assert _values(series, "vwap")[1] == Decimal("17.5")


def test_vwap_window_without_volume_is_undefined(make_bars) -> None:
    bars = make_bars([10, 20], volumes=[0, 0])
    series = compute("vwap", bars, {"period": 2})

    assert _values(series, "vwap") == [None, None]


def test_volume_ma_is_rolling_volume_mean(make_bars) -> None:
    series = compute("volume_ma", make_bars([1, 2, 3], volumes=[1, 2, 3]), {"period": 2})

    assert _values(series, "volume_ma") == [None, Decimal("1.5"), Decimal("2.5")]


def test_close_is_the_bar_close(make_bars) -> None:
    series = compute("close", make_bars([10, 11, 12]))

    assert _values(series, "close") == [Decimal(10), Decimal(11), Decimal(12)]


def test_volume_is_the_bar_volume(make_bars) -> None:
    series = compute("volume", make_bars([10, 11], volumes=[3, 4]))

    assert _values(series, "volume") == [Decimal(3), Decimal(4)]


def test_change_24h_on_daily_bars_compares_the_previous_close(make_bars) -> None:
    """日线上 24 小时就是一根 K 线：与前一根收盘价比，单位是百分比。"""

    series = compute("change_24h", make_bars([10, 10, 11], bar="1d"))

    assert _values(series, "change_24h") == [None, Decimal(0), Decimal(10)]


def test_change_24h_on_hourly_bars_looks_24_bars_back(make_bars) -> None:
    """小时线上 24 小时是 24 根：第 24 根与第 0 根比。"""

    series = compute("change_24h", make_bars([10] * 24 + [11, 12], bar="1h"))

    values = _values(series, "change_24h")
    assert values[:24] == [None] * 24
    assert values[24] == Decimal(10)
    assert values[25] == Decimal(20)


def test_change_24h_without_a_full_day_is_undefined(make_bars) -> None:
    """凑不满 24 小时就没有基期：序列仍然与 K 线对齐，但每点都是 None。"""

    series = compute("change_24h", make_bars([10, 11, 12], bar="1h"))

    assert len(series.points) == 3
    assert _values(series, "change_24h") == [None, None, None]


def test_change_24h_with_a_zero_base_is_undefined(make_bars) -> None:
    """基期收盘价为 0 时涨跌幅没有定义，不返回一个假数字。"""

    series = compute("change_24h", make_bars([0, 5], bar="1d"))

    assert _values(series, "change_24h") == [None, None]


@pytest.mark.parametrize("name", _WARMUP_NAMES)
def test_single_bar_yields_no_points(name: str, make_bars) -> None:
    series = compute(name, make_bars(["10"]))

    assert series.points == ()
