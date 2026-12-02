"""内置指标的计算本体。

全部是纯函数：只读入参、只返回新对象，不碰 IO，也不在模块里留可变的中间状态。
`app.indicators.compute` 负责参数校验与「K 线不足则返回空序列」，这里的函数假定
入参已经过校验、且 K 线数量满足各自的热身长度。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import Decimal

from app.core import Bar, ValidationError
from app.indicators.registry import register_indicator
from app.indicators.types import IndicatorDefinition, Param, ParamValue, Point, Series

_ZERO = Decimal(0)
_ONE = Decimal(1)
_TWO = Decimal(2)
_THREE = Decimal(3)
_HUNDRED = Decimal(100)
_DAY_SECONDS = 86400


def _assemble(
    name: str,
    params: Mapping[str, ParamValue],
    bars: Sequence[Bar],
    outputs: Sequence[str],
    *columns: Sequence[Decimal | None],
) -> Series:
    """把若干列按 K 线顺序拼成序列；每列长度必须与 K 线数量一致。"""

    points = tuple(
        Point(time=bar.open_time, values=dict(zip(outputs, values, strict=True)))
        for bar, values in zip(bars, zip(*columns, strict=True), strict=True)
    )
    return Series(name=name, params=dict(params), points=points)


def _known(value: Decimal | None) -> Decimal:
    """取窗口已成形位置上的值；未定义的位置不会走到这里。"""

    assert value is not None
    return value


def _rolling_mean(values: Sequence[Decimal], period: int) -> list[Decimal | None]:
    """定长窗口均值，前 `period - 1` 个位置为 `None`。"""

    window = sum(values[:period])
    column: list[Decimal | None] = [None] * (period - 1)
    column.append(window / Decimal(period))
    for index in range(period, len(values)):
        window += values[index] - values[index - period]
        column.append(window / Decimal(period))
    return column


def _exponential_mean(values: Sequence[Decimal], period: int) -> list[Decimal | None]:
    """指数移动平均：首值取前 `period` 个的算术平均，之后按 `2/(n+1)` 的权重递推。"""

    alpha = _TWO / Decimal(period + 1)
    previous = sum(values[:period]) / Decimal(period)
    column: list[Decimal | None] = [None] * (period - 1)
    column.append(previous)
    for value in values[period:]:
        previous = alpha * value + (_ONE - alpha) * previous
        column.append(previous)
    return column


def sma(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """简单移动平均：最近 N 根收盘价的算术平均。"""

    period = int(params["period"])
    return _assemble(
        "sma", params, bars, ("sma",), _rolling_mean([bar.close for bar in bars], period)
    )


def ema(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """指数移动平均：首值取前 N 根收盘价的算术平均，之后按权重递推。"""

    period = int(params["period"])
    return _assemble(
        "ema", params, bars, ("ema",), _exponential_mean([bar.close for bar in bars], period)
    )


def _rsi_value(avg_gain: Decimal, avg_loss: Decimal) -> Decimal | None:
    """RSI 的取值：无下跌时顶在 100，涨跌都没有（全平）时无方向返回 `None`。"""

    if avg_loss == 0:
        return None if avg_gain == 0 else _HUNDRED
    return _HUNDRED - _HUNDRED / (_ONE + avg_gain / avg_loss)


def rsi(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """相对强弱指标：涨跌幅的 Wilder 平滑。"""

    period = int(params["period"])
    closes = [bar.close for bar in bars]
    gains: list[Decimal] = []
    losses: list[Decimal] = []
    for index in range(1, len(closes)):
        delta = closes[index] - closes[index - 1]
        gains.append(max(delta, _ZERO))
        losses.append(max(-delta, _ZERO))
    avg_gain = sum(gains[:period]) / Decimal(period)
    avg_loss = sum(losses[:period]) / Decimal(period)
    column: list[Decimal | None] = [None] * period
    column.append(_rsi_value(avg_gain, avg_loss))
    for gain, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + gain) / Decimal(period)
        avg_loss = (avg_loss * (period - 1) + loss) / Decimal(period)
        column.append(_rsi_value(avg_gain, avg_loss))
    return _assemble("rsi", params, bars, ("rsi",), column)


def macd(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """指数平滑异同移动平均：快慢线之差、其信号线与柱状差。"""

    fast = int(params["fast"])
    slow = int(params["slow"])
    signal = int(params["signal"])
    closes = [bar.close for bar in bars]
    fast_line = _exponential_mean(closes, fast)
    slow_line = _exponential_mean(closes, slow)
    offset = slow - 1
    macd_values = [
        _known(fast_line[index]) - _known(slow_line[index]) for index in range(offset, len(closes))
    ]
    signal_values = _exponential_mean(macd_values, signal)
    histogram = [
        None if value is None else difference - value
        for difference, value in zip(macd_values, signal_values, strict=True)
    ]
    pad: list[Decimal | None] = [None] * offset
    return _assemble(
        "macd",
        params,
        bars,
        ("macd", "signal", "hist"),
        pad + macd_values,
        pad + signal_values,
        pad + histogram,
    )


def _true_ranges(bars: Sequence[Bar]) -> list[Decimal]:
    """逐根真实波幅：首根没有上一根收盘价，取当根高低差。

    ATR 与 ADX 共用这一份：各写一遍必然算出两个值。
    """

    ranges: list[Decimal] = [bars[0].high - bars[0].low]
    for index in range(1, len(bars)):
        current = bars[index]
        previous = bars[index - 1]
        ranges.append(
            max(
                current.high - current.low,
                abs(current.high - previous.close),
                abs(current.low - previous.close),
            )
        )
    return ranges


def _atr_column(bars: Sequence[Bar], period: int) -> list[Decimal | None]:
    """ATR 列：真实波幅的 Wilder 平均，前 `period - 1` 个位置为 `None`。

    ATR 指标与肯特纳通道都读这一份结果，通道宽度因此与 ATR 序列逐点相同。
    """

    ranges = _true_ranges(bars)
    average = sum(ranges[:period]) / Decimal(period)
    column: list[Decimal | None] = [None] * (period - 1)
    column.append(average)
    for value in ranges[period:]:
        average = (average * (period - 1) + value) / Decimal(period)
        column.append(average)
    return column


def atr(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """平均真实波幅：真实波幅首值取当根高低差，之后取 Wilder 平滑。"""

    return _assemble("atr", params, bars, ("atr",), _atr_column(bars, int(params["period"])))


def keltner(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """肯特纳通道：中轨是 EMA 或 SMA，上下轨是中轨加减 N 倍 ATR。

    一条通道就是一个实例。要 2.25 与 3.25 两条通道，就配两个条件、各自带自己的
    `mult`，不在这里返回 `upper_2.25` 这种按参数命名的动态输出。
    """

    period = int(params["period"])
    mult = Decimal(str(params["mult"]))
    closes = [bar.close for bar in bars]
    middle = (
        _rolling_mean(closes, period)
        if params["ma_mode"] == "sma"
        else _exponential_mean(closes, period)
    )
    widths = _atr_column(bars, int(params["atr_period"]))

    upper: list[Decimal | None] = []
    lower: list[Decimal | None] = []
    for center, width in zip(middle, widths, strict=True):
        if center is None or width is None:
            upper.append(None)
            lower.append(None)
            continue
        spread = mult * width
        upper.append(center + spread)
        lower.append(center - spread)
    return _assemble("keltner", params, bars, ("upper", "middle", "lower"), upper, middle, lower)


def _directional_moves(bars: Sequence[Bar]) -> tuple[list[Decimal], list[Decimal]]:
    """逐根 +DM / -DM：首根没有前一根的高低价，两个方向都记 0。"""

    plus: list[Decimal] = [_ZERO]
    minus: list[Decimal] = [_ZERO]
    for index in range(1, len(bars)):
        up = bars[index].high - bars[index - 1].high
        down = bars[index - 1].low - bars[index].low
        plus.append(up if up > down and up > _ZERO else _ZERO)
        minus.append(down if down > up and down > _ZERO else _ZERO)
    return plus, minus


def _directional_index(moved: Decimal, total: Decimal) -> Decimal:
    """趋向指标：该方向变动占平滑真实波幅的百分比；窗口内零波幅时记 0。"""

    return _ZERO if total == 0 else _HUNDRED * moved / total


def adx(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """平均趋向指数：Wilder 平滑的 TR 与 ±DM 给出 ±DI，DX 再平滑一次得到 ADX。

    平滑从第二根起算（首根没有前一根的高低点，算不出方向变动），TR 与 ±DM 因此
    取同一段根数。ADX 需要两个平滑窗口，所以比 ±DI 晚 `period` 根成形。
    """

    period = int(params["period"])
    divisor = Decimal(period)
    ranges = _true_ranges(bars)
    plus, minus = _directional_moves(bars)

    smoothed_tr = sum(ranges[1 : period + 1])
    smoothed_plus = sum(plus[1 : period + 1])
    smoothed_minus = sum(minus[1 : period + 1])

    count = len(bars)
    plus_column: list[Decimal | None] = [None] * count
    minus_column: list[Decimal | None] = [None] * count
    dx: list[Decimal | None] = [None] * count

    for index in range(period, count):
        if index > period:
            smoothed_tr = smoothed_tr - smoothed_tr / divisor + ranges[index]
            smoothed_plus = smoothed_plus - smoothed_plus / divisor + plus[index]
            smoothed_minus = smoothed_minus - smoothed_minus / divisor + minus[index]
        current_plus = _directional_index(smoothed_plus, smoothed_tr)
        current_minus = _directional_index(smoothed_minus, smoothed_tr)
        total = current_plus + current_minus
        plus_column[index] = current_plus
        minus_column[index] = current_minus
        dx[index] = _ZERO if total == 0 else _HUNDRED * abs(current_plus - current_minus) / total

    start = 2 * period - 1
    adx_column: list[Decimal | None] = [None] * start
    average = sum(_known(value) for value in dx[period : 2 * period]) / divisor
    adx_column.append(average)
    for index in range(start + 1, count):
        average = (average * (period - 1) + _known(dx[index])) / divisor
        adx_column.append(average)

    return _assemble(
        "adx",
        params,
        bars,
        ("adx", "plus_di", "minus_di"),
        adx_column,
        plus_column,
        minus_column,
    )


def bollinger(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """布林带：移动平均为中轨，上下轨是中轨加减 N 倍总体标准差。"""

    period = int(params["period"])
    width = Decimal(str(params["num_std"]))
    closes = [bar.close for bar in bars]
    middle = _rolling_mean(closes, period)
    upper: list[Decimal | None] = []
    lower: list[Decimal | None] = []
    for index in range(period - 1, len(closes)):
        center = _known(middle[index])
        window = closes[index - period + 1 : index + 1]
        variance = sum((value - center) ** 2 for value in window) / Decimal(period)
        spread = variance.sqrt() * width
        upper.append(center + spread)
        lower.append(center - spread)
    pad: list[Decimal | None] = [None] * (period - 1)
    return _assemble(
        "bollinger", params, bars, ("upper", "middle", "lower"), pad + upper, middle, pad + lower
    )


def vwap(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """成交量加权均价：窗口内典型价的成交量加权平均，窗口零成交量时该点为 `None`。"""

    period = int(params["period"])
    typical = [(bar.high + bar.low + bar.close) / _THREE for bar in bars]
    volumes = [bar.volume for bar in bars]
    column: list[Decimal | None] = [None] * (period - 1)
    for index in range(period - 1, len(bars)):
        start = index - period + 1
        total = sum(volumes[start : index + 1])
        if total == 0:
            column.append(None)
            continue
        weighted = sum(
            typical[position] * volumes[position] for position in range(start, index + 1)
        )
        column.append(weighted / total)
    return _assemble("vwap", params, bars, ("vwap",), column)


def volume_ma(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """成交量移动平均：最近 N 根成交量的算术平均。"""

    period = int(params["period"])
    return _assemble(
        "volume_ma",
        params,
        bars,
        ("volume_ma",),
        _rolling_mean([bar.volume for bar in bars], period),
    )


def close_price(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """收盘价本身：条件左值里「价格」这一列，不做任何加工。"""

    return _assemble("close", params, bars, ("close",), [bar.close for bar in bars])


def volume(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """成交量本身：不做加工，供条件直接比较。"""

    return _assemble("volume", params, bars, ("volume",), [bar.volume for bar in bars])


def _day_lookback(seconds: int) -> int:
    """24 小时相当于多少根该周期的 K 线；一分钟级也只有 1440 根。"""

    return max(1, _DAY_SECONDS // seconds)


def change_24h(bars: Sequence[Bar], params: Mapping[str, ParamValue]) -> Series:
    """24 小时涨跌幅（百分比）：与 24 小时前的收盘价比，按 K 线周期折算根数。

    一天需要多少根 K 线由每根 K 线自带的周期秒数决定，因此同一份实现在 `1d` 上
    比较前一根、在 `1h` 上比较前 24 根。凑不满 24 小时的位置是 `None`（没有基期
    就没有涨跌幅），前一根收盘价为 0 的位置同样是 `None`。
    """

    lookback = _day_lookback(bars[0].timeframe.seconds)
    closes = [bar.close for bar in bars]
    column: list[Decimal | None] = [None] * min(lookback, len(closes))
    for index in range(lookback, len(closes)):
        base = closes[index - lookback]
        column.append(None if base == 0 else (closes[index] - base) / base * _HUNDRED)
    return _assemble("change_24h", params, bars, ("change_24h",), column)


def _single_bar_warmup(params: Mapping[str, ParamValue]) -> int:
    return 1


def _change_24h_warmup(params: Mapping[str, ParamValue]) -> int:
    """一根 K 线没有基期可比，至少两根才可能算出涨跌幅。"""

    return 2


def _period_warmup(params: Mapping[str, ParamValue]) -> int:
    return int(params["period"])


def _keltner_warmup(params: Mapping[str, ParamValue]) -> int:
    """中轨与通道宽度都成形之后才可能有上下轨，取两者中更长的那个周期。"""

    return max(int(params["period"]), int(params["atr_period"]))


def _adx_warmup(params: Mapping[str, ParamValue]) -> int:
    """±DI 在第一个平滑窗口后成形，ADX 还要再用一个窗口平滑 DX。"""

    return 2 * int(params["period"])


def _rsi_warmup(params: Mapping[str, ParamValue]) -> int:
    return int(params["period"]) + 1


def _macd_warmup(params: Mapping[str, ParamValue]) -> int:
    return int(params["slow"]) + int(params["signal"]) - 1


def _macd_check(params: Mapping[str, ParamValue]) -> None:
    if int(params["fast"]) >= int(params["slow"]):
        raise ValidationError("macd 的 fast 必须小于 slow")


register_indicator(
    IndicatorDefinition(
        name="sma",
        title="简单移动平均",
        summary="收盘价在最近 N 根 K 线上的算术平均。",
        inputs=("close",),
        outputs=("sma",),
        params=(Param("period", "周期", "int", 20, 1, 500),),
        min_length=20,
    ),
    warmup=_period_warmup,
    compute=sma,
)

register_indicator(
    IndicatorDefinition(
        name="ema",
        title="指数移动平均",
        summary="收盘价的指数移动平均, 首值取前 N 根的算术平均。",
        inputs=("close",),
        outputs=("ema",),
        params=(Param("period", "周期", "int", 20, 1, 500),),
        min_length=20,
    ),
    warmup=_period_warmup,
    compute=ema,
)

register_indicator(
    IndicatorDefinition(
        name="rsi",
        title="相对强弱指标",
        summary="涨跌幅的 Wilder 平滑, 全平序列无方向。",
        inputs=("close",),
        outputs=("rsi",),
        params=(Param("period", "周期", "int", 14, 1, 500),),
        min_length=15,
    ),
    warmup=_rsi_warmup,
    compute=rsi,
)

register_indicator(
    IndicatorDefinition(
        name="macd",
        title="指数平滑异同移动平均",
        summary="快慢指数均线之差, 及其信号线与柱状差。",
        inputs=("close",),
        outputs=("macd", "signal", "hist"),
        params=(
            Param("fast", "快线周期", "int", 12, 1, 500),
            Param("slow", "慢线周期", "int", 26, 1, 500),
            Param("signal", "信号线周期", "int", 9, 1, 500),
        ),
        min_length=34,
    ),
    warmup=_macd_warmup,
    compute=macd,
    check=_macd_check,
)

register_indicator(
    IndicatorDefinition(
        name="atr",
        title="平均真实波幅",
        summary="真实波幅的 Wilder 平均。",
        inputs=("high", "low", "close"),
        outputs=("atr",),
        params=(Param("period", "周期", "int", 14, 1, 500),),
        min_length=14,
    ),
    warmup=_period_warmup,
    compute=atr,
)


register_indicator(
    IndicatorDefinition(
        name="adx",
        title="平均趋向指数",
        summary="Wilder 平滑的趋向指数, 同时给出 +DI 与 -DI。",
        inputs=("high", "low", "close"),
        outputs=("adx", "plus_di", "minus_di"),
        params=(Param("period", "周期", "int", 14, 1, 500),),
        min_length=28,
    ),
    warmup=_adx_warmup,
    compute=adx,
)

register_indicator(
    IndicatorDefinition(
        name="bollinger",
        title="布林带",
        summary="移动平均中轨, 上下轨为中轨加减 N 倍标准差。",
        inputs=("close",),
        outputs=("upper", "middle", "lower"),
        params=(
            Param("period", "周期", "int", 20, 1, 500),
            Param("num_std", "标准差倍数", "float", 2.0, 0.1, 10.0),
        ),
        min_length=20,
    ),
    warmup=_period_warmup,
    compute=bollinger,
)


register_indicator(
    IndicatorDefinition(
        name="keltner",
        title="肯特纳通道",
        summary="移动平均中轨, 上下轨为中轨加减 N 倍 ATR。",
        inputs=("high", "low", "close"),
        outputs=("upper", "middle", "lower"),
        params=(
            Param("period", "周期", "int", 20, 1, 500),
            Param("ma_mode", "中轨均线", "string", "ema", options=("ema", "sma")),
            Param("atr_period", "ATR 周期", "int", 20, 1, 500),
            Param("mult", "通道倍数", "float", 2.0, 0.1, 10.0),
        ),
        min_length=20,
    ),
    warmup=_keltner_warmup,
    compute=keltner,
)

register_indicator(
    IndicatorDefinition(
        name="vwap",
        title="成交量加权均价",
        summary="窗口内典型价的成交量加权平均。",
        inputs=("high", "low", "close", "volume"),
        outputs=("vwap",),
        params=(Param("period", "周期", "int", 20, 1, 500),),
        min_length=20,
    ),
    warmup=_period_warmup,
    compute=vwap,
)

register_indicator(
    IndicatorDefinition(
        name="volume_ma",
        title="成交量移动平均",
        summary="成交量的算术移动平均。",
        inputs=("volume",),
        outputs=("volume_ma",),
        params=(Param("period", "周期", "int", 20, 1, 500),),
        min_length=20,
    ),
    warmup=_period_warmup,
    compute=volume_ma,
)

register_indicator(
    IndicatorDefinition(
        name="close",
        title="收盘价",
        summary="每根 K 线的收盘价本身，不做加工。",
        inputs=("close",),
        outputs=("close",),
        params=(),
        min_length=1,
    ),
    warmup=_single_bar_warmup,
    compute=close_price,
)

register_indicator(
    IndicatorDefinition(
        name="volume",
        title="成交量",
        summary="每根 K 线的成交量本身，不做加工。",
        inputs=("volume",),
        outputs=("volume",),
        params=(),
        min_length=1,
    ),
    warmup=_single_bar_warmup,
    compute=volume,
)

register_indicator(
    IndicatorDefinition(
        name="change_24h",
        title="24 小时涨跌幅",
        summary="与 24 小时前的收盘价比, 按 K 线周期折算比较的根数; 单位是百分比。",
        inputs=("close",),
        outputs=("change_24h",),
        params=(),
        min_length=2,
    ),
    warmup=_change_24h_warmup,
    compute=change_24h,
)
