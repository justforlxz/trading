"""自选异动规则的纯函数：文档校验、覆盖合并、阈值换算、判定窗口与幅度。

## 判定口径（本模块是唯一出处）

- 一律读**已收盘** K 线：窗口就是一根 K 线，`4h` 用四根连续的 `1h` 合成一根。
  未收盘的 bar 会继续变动，拿它判定等于「事后被改写的提醒」。
- `change_pct` =（收盘 − 开盘）÷ 开盘 × 100；`amplitude` =（最高 − 最低）÷ 开盘 × 100。
  两个口径都以**窗口自身**为基准，因此 `payload` 里的窗口起止时间与幅度是同一件事。
- `atr` 阈值 = `atr_multiple × ATR(atr_period) ÷ 最新已收盘日线收盘 × 100`；
  `absolute` 阈值就是填写的百分比。没有日线的标的算不出 `atr` 阈值（返回 `None`），
  调用方跳过该规则并在状态接口里说明，不用其它周期插值凑。
- 触发条件 `|幅度| ≥ 阈值`；`direction` 只对 `change_pct` 生效（振幅没有方向）。

## 三层结构

`templates` 对全部自选生效；`overrides[标的]` 里的同一 `template_id` **只替换给出的
键**，没给出的键继续继承模板。覆盖不是「新增一条规则」，删掉覆盖即完全跟随模板。

## 不做的事

规则只描述「哪个周期、多大幅度、走哪些渠道、多久内不重复」。价格穿越、均线穿越、
成交量放大需要额外的参数（价位、均线周期、量比倍数），本版规则模型里没有这些字段，
也就不支持——不在校验层偷偷放行一个解释不了的 `kind`。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from app.alerts.rules import AlertCandidate
from app.core import Bar, Timeframe, ValidationError

__all__ = [
    "MAX_ABSOLUTE_PCT",
    "MAX_ATR_MULTIPLE",
    "MAX_COOLDOWN_MINUTES",
    "MAX_OVERRIDES_PER_INSTRUMENT",
    "MAX_OVERRIDE_INSTRUMENTS",
    "NOTIFY_CHANNELS",
    "NOTIFY_DIRECTIONS",
    "NOTIFY_PERIODS",
    "NOTIFY_RULE_KINDS",
    "PERIOD_SOURCE_BAR",
    "RULE_VERSION",
    "THRESHOLD_MODES",
    "BarWindow",
    "NotifyRule",
    "PeriodState",
    "closed_windows",
    "fixed_of",
    "metric_pct",
    "normalize_document",
    "period_state",
    "resolved_rules",
    "text_of",
    "threshold_pct",
    "trigger_candidate",
]

#: 监控类型白名单。两者都只读一根 K 线，不需要额外参数。
NOTIFY_RULE_KINDS: tuple[str, ...] = ("change_pct", "amplitude")
#: 周期白名单。`30m` 不在周期枚举里（`app.core.types._BAR_SECONDS` 没有它），
#: 因此不可选；要开放得先在枚举与上游映射里各加一行。
NOTIFY_PERIODS: tuple[str, ...] = ("5m", "15m", "1h", "4h", "1d")
NOTIFY_DIRECTIONS: tuple[str, ...] = ("both", "up", "down")
THRESHOLD_MODES: tuple[str, ...] = ("atr", "absolute")
#: 渠道白名单与 `app.events` 的通道注册表同名。
NOTIFY_CHANNELS: tuple[str, ...] = ("browser", "telegram", "webhook")
#: 判定数据源：周期 → 读哪一条 `candles` 序列。`4h` 由四根 `1h` 合成。
PERIOD_SOURCE_BAR: dict[str, str] = {
    "5m": "5m",
    "15m": "15m",
    "1h": "1h",
    "4h": "1h",
    "1d": "1d",
}
#: 覆盖里可以出现的键（`template_id` 只用来指向模板，不是被覆盖的值）。
_OVERRIDABLE: tuple[str, ...] = (
    "kind",
    "period",
    "direction",
    "threshold_mode",
    "atr_multiple",
    "absolute",
    "channels",
    "cooldown_minutes",
    "enabled",
)
DEFAULT_COOLDOWN_MINUTES = 10
MAX_COOLDOWN_MINUTES = 1440
MAX_TEMPLATES = 50
#: 覆盖的规模上限：文档整份存进 `settings.notify_rules` 并逐条回显，不设上限时
#: 一份请求就能把它撑成几兆。
MAX_OVERRIDE_INSTRUMENTS = 50
MAX_OVERRIDES_PER_INSTRUMENT = 50
#: 阈值上限。比这更大的数没有交易含义，而 `Decimal` 默认 28 位精度下 `quantize`
#: 会抛 `InvalidOperation`——一个「正数」就能把状态接口和提醒扫描一起打成 500。
MAX_ABSOLUTE_PCT = Decimal("10000")
MAX_ATR_MULTIPLE = Decimal("100")
#: 模板标识进 `alert_events.rule_id`（`String(64)`）时前缀是 `watchlist_rule_`，
#: 因此标识本身不能超过 48 个字符。
MAX_TEMPLATE_ID_LENGTH = 40
#: 标的标识的长度上限，只用来挡住明显坏掉的值。
MAX_SYMBOL_LENGTH = 64
ATR_PERIOD_MIN = 2
ATR_PERIOD_MAX = 200
RULE_VERSION = "watchlist-rule-v1"
#: 规则产出的 `rule_id` 前缀：`watchlist_breadth` 是自选整体走弱那条老规则，
#: 加前缀让两类规则一眼分得开，也避免模板标识恰好叫 `breadth` 时撞车。
RULE_ID_PREFIX = "watchlist_rule_"
#: 比对用精度：阈值与幅度都留四位小数，显示时再按两位取。
_COMPARE_QUANTUM = Decimal("0.0001")
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class NotifyRule:
    """一条生效规则：模板与覆盖合并后的结果。

    `source` 回答「这个标的上有没有覆盖」；`overridden` 是实际被覆盖的键，
    界面据此高亮覆盖行并显示改成什么，判定只看合并后的值。
    """

    template_id: str
    kind: str
    period: str
    direction: str
    threshold_mode: str
    atr_multiple: Decimal | None
    absolute: Decimal | None
    channels: tuple[str, ...]
    cooldown_minutes: int
    enabled: bool
    source: str
    overridden: tuple[str, ...]

    @property
    def rule_id(self) -> str:
        """写进提醒表的规则标识；同一模板在全部标的上共用。"""

        return f"{RULE_ID_PREFIX}{self.template_id}"


@dataclass(frozen=True, slots=True)
class BarWindow:
    """一根已收盘的判定窗口：可以是单根 K 线，也可以是四根 `1h` 合成的一根。"""

    start: datetime
    end: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal


@dataclass(frozen=True, slots=True)
class PeriodState:
    """某个标的某个周期的就绪状态。

    `waiting_close` 表示当前这根窗口还没收盘（正常状态，提醒会在它收盘之后产生）；
    `stale` 表示库里比当前时间落后了**整根以上**（同步没跟上），此时不判定也不假装
    有数据；`no_data` 表示该周期一根都没有。

    落后一根不算 `stale`：收盘之后上游要结算、同步要等一个调度轮次，这一分钟里库里
    还只有上一根，把它说成「数据滞后」会让界面每五分钟闪一次黄。真正断流是连续两根
    都没有，那时才值得提示。
    """

    state: str
    window: BarWindow | None
    next_close_at: datetime | None


def normalize_document(document: Mapping[str, Any]) -> dict[str, Any]:
    """校验并补全一份规则文档；违规抛 `ValidationError`（HTTP 400），报出是哪一项。"""

    if not isinstance(document, Mapping):
        raise ValidationError("通知规则文档必须是 JSON 对象")

    atr_multiple = _positive_decimal(
        document.get("atr_multiple", "1.5"),
        "atr_multiple",
        allow_none=False,
        maximum=MAX_ATR_MULTIPLE,
    )
    assert atr_multiple is not None  # allow_none=False 已排除 None，仅供类型收窄
    # 存回用户填的原文（`3.0` 不缩成 `3`）：`PUT` 之后原样读回是接口承诺的一部分。
    multiple_text = _input_text(document.get("atr_multiple", "1.5"))
    atr_period = _bounded_int(
        document.get("atr_period", 20), "atr_period", ATR_PERIOD_MIN, ATR_PERIOD_MAX
    )
    auto_threshold = document.get("auto_threshold", True)
    if not isinstance(auto_threshold, bool):
        raise ValidationError("auto_threshold: 必须是布尔值")

    raw_templates = document.get("templates", [])
    if not isinstance(raw_templates, list):
        raise ValidationError("templates: 必须是数组")
    if len(raw_templates) > MAX_TEMPLATES:
        raise ValidationError(f"templates: 最多 {MAX_TEMPLATES} 条，收到 {len(raw_templates)} 条")

    templates: list[dict[str, Any]] = []
    seen: set[str] = set()
    for position, raw in enumerate(raw_templates):
        template = _normalize_template(raw, f"templates[{position}]", atr_multiple)
        if template["id"] in seen:
            raise ValidationError(f"templates[{position}].id: 模板标识重复 {template['id']}")
        seen.add(template["id"])
        templates.append(template)

    overrides = _normalize_overrides(document.get("overrides", {}), seen)

    return {
        "auto_threshold": auto_threshold,
        "atr_period": atr_period,
        "atr_multiple": multiple_text,
        "templates": templates,
        "overrides": overrides,
    }


def resolved_rules(document: Mapping[str, Any], symbol: str) -> list[NotifyRule]:
    """某标的的生效规则清单（按模板顺序），覆盖只替换给出的键。"""

    raw_templates = document.get("templates", [])
    templates: list[Mapping[str, Any]] = (
        [item for item in raw_templates if isinstance(item, Mapping)]
        if isinstance(raw_templates, list)
        else []
    )
    raw_overrides = document.get("overrides", {})
    entries: Iterable[Any] = ()
    if isinstance(raw_overrides, Mapping):
        candidate = raw_overrides.get(symbol, ())
        entries = candidate if isinstance(candidate, list) else ()
    patches = {
        str(entry.get("template_id")): entry
        for entry in entries
        if isinstance(entry, Mapping) and isinstance(entry.get("template_id"), str)
    }
    rules: list[NotifyRule] = []
    for template in templates:
        template_id = template.get("id")
        if not isinstance(template_id, str):
            continue
        patch = patches.get(template_id)
        merged = dict(template)
        overridden: tuple[str, ...] = ()
        if patch is not None:
            overridden = tuple(key for key in _OVERRIDABLE if key in patch)
            merged.update({key: patch[key] for key in overridden})
        rules.append(_rule_from(merged, overridden))
    return rules


def threshold_pct(
    rule: NotifyRule, atr: Decimal | None, *, auto_threshold: bool = True
) -> Decimal | None:
    """这条规则在当前标的上的阈值（百分比）。

    `None` 表示「这条规则现在判不了」，有两种原因，调用方要分开说：

    - `auto_threshold=False`：用户关掉了自动阈值，`atr` 模式的规则一律不判定；
    - 没有已收盘日线（`atr is None`）：算不出 ATR，不用别的周期插值凑。

    `absolute` 模式与自动阈值开关无关：手填的百分比不需要 ATR。
    """

    if rule.threshold_mode == "absolute":
        return rule.absolute
    if not auto_threshold or atr is None or rule.atr_multiple is None:
        return None
    return rule.atr_multiple * atr


def closed_windows(period: str, bars: Sequence[Bar], *, now: datetime) -> list[BarWindow]:
    """按周期把 K 线整理成**已收盘**窗口，按起点升序。

    `4h` 只接受四根首尾相接的 `1h`（中间缺一根就不合成，避免用补出来的空档当窗口）；
    其余周期一根 K 线就是一根窗口。`now` 只用来挡掉尚未收盘的窗口。
    """

    if period not in PERIOD_SOURCE_BAR:
        raise ValidationError(f"未知周期 {period!r}")
    step = _step(period)
    ordered = sorted((bar for bar in bars if bar.confirm), key=lambda bar: bar.open_time)
    if period != "4h":
        return [
            BarWindow(
                start=bar.open_time,
                end=bar.open_time + step,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
            )
            for bar in ordered
            if bar.open_time + step <= now
        ]

    hours = _step("1h")
    buckets: dict[datetime, list[Bar]] = {}
    for bar in ordered:
        buckets.setdefault(_floor(bar.open_time, step), []).append(bar)
    windows: list[BarWindow] = []
    for start in sorted(buckets):
        group = buckets[start]
        if len(group) != 4:
            continue
        contiguous = all(group[index].open_time == start + hours * index for index in range(4))
        end = start + step
        if not contiguous or end > now:
            continue
        windows.append(
            BarWindow(
                start=start,
                end=end,
                open=group[0].open,
                high=max(bar.high for bar in group),
                low=min(bar.low for bar in group),
                close=group[-1].close,
            )
        )
    return windows


def period_state(period: str, bars: Sequence[Bar], *, now: datetime) -> PeriodState:
    """该周期当前的判定状态与最新一根已收盘窗口。"""

    windows = closed_windows(period, bars, now=now)
    if not windows:
        return PeriodState(state="no_data", window=None, next_close_at=None)
    latest = windows[-1]
    step = _step(period)
    next_close_at = latest.end + step
    # 连续两根都没有新数据才算落后：一根的空白属于「上游刚收盘、同步还没写上」。
    if now < latest.end + step * 2:
        return PeriodState(state="waiting_close", window=latest, next_close_at=next_close_at)
    return PeriodState(state="stale", window=latest, next_close_at=next_close_at)


def metric_pct(window: BarWindow, kind: str) -> Decimal | None:
    """窗口幅度（百分比）；开盘价非正时返回 `None`（算不出比率）。"""

    if window.open <= 0:
        return None
    if kind == "change_pct":
        return (window.close - window.open) / window.open * _HUNDRED
    if kind == "amplitude":
        return (window.high - window.low) / window.open * _HUNDRED
    raise ValidationError(f"未知监控类型 {kind!r}")


def trigger_candidate(
    symbol: str,
    rule: NotifyRule,
    window: BarWindow,
    threshold: Decimal,
    *,
    moment: datetime,
) -> AlertCandidate | None:
    """窗口幅度是否跨过阈值；跨过就产出一条 `watchlist` 候选。"""

    metric = metric_pct(window, rule.kind)
    if metric is None:
        return None
    if not _direction_allows(rule, metric):
        return None
    if _quantized(abs(metric), _COMPARE_QUANTUM) < _quantized(threshold, _COMPARE_QUANTUM):
        return None

    label = "涨跌幅" if rule.kind == "change_pct" else "振幅"
    threshold_text = fixed_of(threshold)
    metric_text = fixed_of(metric)
    mode_text = (
        f"{text_of(rule.atr_multiple)} × ATR" if rule.threshold_mode == "atr" else "手动阈值"
    )
    return AlertCandidate(
        type="watchlist",
        severity="warning",
        instrument_id=symbol,
        rule_id=rule.rule_id,
        rule_version=RULE_VERSION,
        title=f"{symbol} {rule.period} {label} {metric_text}%",
        detail=(
            f"{symbol} {rule.period}（{_stamp(window.start)} 至 {_stamp(window.end)} UTC）"
            f"{label} {metric_text}%，超过阈值 {threshold_text}%（{mode_text}）"
        ),
        dedup_key=f"watchlist|{rule.rule_id}|{symbol}|{window.start.isoformat()}|"
        f"{'down' if metric < 0 else 'up'}",
        triggered_at=moment,
        payload={
            "template_id": rule.template_id,
            "kind": rule.kind,
            "kind_label": label,
            "period": rule.period,
            "direction": rule.direction,
            "threshold_mode": rule.threshold_mode,
            "atr_multiple": None if rule.atr_multiple is None else text_of(rule.atr_multiple),
            "absolute": None if rule.absolute is None else text_of(rule.absolute),
            "threshold_pct": threshold_text,
            "metric_pct": metric_text,
            "window_start": _iso(window.start),
            "window_end": _iso(window.end),
            "channels": list(rule.channels),
        },
    )


def period_lookback(period: str) -> timedelta:
    """只为取到「最新一根已收盘窗口」所需的回看长度；多读几根不影响判定。"""

    return {
        "5m": timedelta(days=2),
        "15m": timedelta(days=3),
        "1h": timedelta(days=10),
        "4h": timedelta(days=10),
        "1d": timedelta(days=30),
    }[period]


def _normalize_template(raw: object, path: str, default_multiple: Decimal) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValidationError(f"{path}: 必须是 JSON 对象")
    template_id = raw.get("id")
    if not isinstance(template_id, str) or not template_id.strip():
        raise ValidationError(f"{path}.id: 必须是非空字符串")
    template_id = template_id.strip()
    if len(template_id) > MAX_TEMPLATE_ID_LENGTH:
        raise ValidationError(
            f"{path}.id: 最长 {MAX_TEMPLATE_ID_LENGTH} 个字符，收到 {len(template_id)} 个"
        )

    kind = _choice(raw.get("kind"), f"{path}.kind", NOTIFY_RULE_KINDS)
    period = _choice(raw.get("period"), f"{path}.period", NOTIFY_PERIODS)
    direction = _choice(raw.get("direction"), f"{path}.direction", NOTIFY_DIRECTIONS)
    threshold_mode = _choice(raw.get("threshold_mode"), f"{path}.threshold_mode", THRESHOLD_MODES)

    raw_multiple = raw.get("atr_multiple")
    if raw_multiple is None or (isinstance(raw_multiple, str) and not raw_multiple.strip()):
        multiple_text = text_of(default_multiple)
    else:
        _positive_decimal(
            raw_multiple, f"{path}.atr_multiple", allow_none=False, maximum=MAX_ATR_MULTIPLE
        )
        multiple_text = _input_text(raw_multiple)
    raw_absolute = raw.get("absolute")
    _positive_decimal(raw_absolute, f"{path}.absolute", allow_none=True, maximum=MAX_ABSOLUTE_PCT)
    if threshold_mode == "absolute" and raw_absolute is None:
        raise ValidationError(f"{path}.absolute: 阈值方式为手动百分比时必须填写百分比")

    return {
        "id": template_id,
        "kind": kind,
        "period": period,
        "direction": direction,
        "threshold_mode": threshold_mode,
        "atr_multiple": multiple_text,
        "absolute": None if raw_absolute is None else _input_text(raw_absolute),
        "channels": _channels(raw.get("channels"), f"{path}.channels"),
        "cooldown_minutes": _bounded_int(
            raw.get("cooldown_minutes", DEFAULT_COOLDOWN_MINUTES),
            f"{path}.cooldown_minutes",
            0,
            MAX_COOLDOWN_MINUTES,
        ),
        "enabled": _bool(raw.get("enabled", True), f"{path}.enabled"),
    }


def _normalize_overrides(raw: object, template_ids: set[str]) -> dict[str, list[Any]]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise ValidationError("overrides: 必须是「标的 → 覆盖数组」的对象")

    if len(raw) > MAX_OVERRIDE_INSTRUMENTS:
        raise ValidationError(
            f"overrides: 最多 {MAX_OVERRIDE_INSTRUMENTS} 个标的，收到 {len(raw)} 个"
        )
    cleaned: dict[str, list[Any]] = {}
    for symbol, entries in raw.items():
        if not isinstance(symbol, str) or not symbol.strip():
            raise ValidationError("overrides: 键必须是非空标的标识")
        symbol = symbol.strip()
        if len(symbol) > MAX_SYMBOL_LENGTH:
            raise ValidationError(f"overrides[{symbol}]: 标的标识过长")
        if not isinstance(entries, list):
            raise ValidationError(f"overrides[{symbol}]: 必须是数组")
        if len(entries) > MAX_OVERRIDES_PER_INSTRUMENT:
            raise ValidationError(
                f"overrides[{symbol}]: 最多 {MAX_OVERRIDES_PER_INSTRUMENT} 条覆盖，"
                f"收到 {len(entries)} 条"
            )
        seen: set[str] = set()
        patches: list[dict[str, Any]] = []
        for position, entry in enumerate(entries):
            path = f"overrides[{symbol}][{position}]"
            if not isinstance(entry, Mapping):
                raise ValidationError(f"{path}: 必须是 JSON 对象")
            template_id = entry.get("template_id")
            if not isinstance(template_id, str) or not template_id.strip():
                raise ValidationError(f"{path}.template_id: 必须是非空字符串")
            template_id = template_id.strip()
            if template_id not in template_ids:
                raise ValidationError(f"{path}.template_id: 模板 {template_id} 不存在")
            if template_id in seen:
                raise ValidationError(f"{path}.template_id: 同一标的上重复覆盖 {template_id}")
            seen.add(template_id)
            patch: dict[str, Any] = {"template_id": template_id}
            for key, value in entry.items():
                if key == "template_id":
                    continue
                if key not in _OVERRIDABLE:
                    allowed = ", ".join(_OVERRIDABLE)
                    raise ValidationError(f"{path}.{key}: 不能覆盖这个键；可覆盖 {allowed}")
                patch[key] = _override_value(key, value, f"{path}.{key}")
            patches.append(patch)
        if patches:
            cleaned[symbol] = patches
    return cleaned


def _override_value(key: str, value: object, path: str) -> Any:
    """覆盖值只允许「给出一个有效值」；显式 `null` 会让「继承」与「清空」分不清。"""

    if value is None:
        raise ValidationError(f"{path}: 覆盖值不能为 null；要恢复继承请删掉这个键或整条覆盖")
    if key == "kind":
        return _choice(value, path, NOTIFY_RULE_KINDS)
    if key == "period":
        return _choice(value, path, NOTIFY_PERIODS)
    if key == "direction":
        return _choice(value, path, NOTIFY_DIRECTIONS)
    if key == "threshold_mode":
        return _choice(value, path, THRESHOLD_MODES)
    if key == "atr_multiple":
        _positive_decimal(value, path, allow_none=False, maximum=MAX_ATR_MULTIPLE)
        return _input_text(value)
    if key == "absolute":
        _positive_decimal(value, path, allow_none=False, maximum=MAX_ABSOLUTE_PCT)
        return _input_text(value)
    if key == "channels":
        return _channels(value, path)
    if key == "cooldown_minutes":
        return _bounded_int(value, path, 0, MAX_COOLDOWN_MINUTES)
    return _bool(value, path)


def _rule_from(values: Mapping[str, Any], overridden: tuple[str, ...]) -> NotifyRule:
    return NotifyRule(
        template_id=str(values.get("id")),
        kind=str(values.get("kind")),
        period=str(values.get("period")),
        direction=str(values.get("direction")),
        threshold_mode=str(values.get("threshold_mode")),
        atr_multiple=_decimal_or_none(values.get("atr_multiple")),
        absolute=_decimal_or_none(values.get("absolute")),
        channels=tuple(values.get("channels") or ()),
        cooldown_minutes=int(values.get("cooldown_minutes") or 0),
        enabled=bool(values.get("enabled", True)),
        source="override" if overridden else "inherit",
        overridden=overridden,
    )


def _direction_allows(rule: NotifyRule, metric: Decimal) -> bool:
    """方向筛选只对 `change_pct` 生效：振幅没有正负，套方向会把它永远挡掉。"""

    if rule.kind != "change_pct" or rule.direction == "both":
        return True
    if rule.direction == "up":
        return metric > 0
    return metric < 0


def _channels(value: object, path: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ValidationError(f"{path}: 至少选一个渠道")
    cleaned: list[str] = []
    for item in value:
        name = _choice(item, path, NOTIFY_CHANNELS)
        if name not in cleaned:
            cleaned.append(name)
    return cleaned


def _choice(value: object, path: str, allowed: Sequence[str]) -> str:
    if not isinstance(value, str) or value not in allowed:
        options = " / ".join(allowed)
        raise ValidationError(f"{path}: {value!r} 不在允许范围（{options}）")
    return value


def _positive_decimal(
    value: object, path: str, *, allow_none: bool, maximum: Decimal
) -> Decimal | None:
    """正数校验：有限、大于 0、不超过上限。

    上限不是形式主义：`Decimal` 默认 28 位精度，`1e30` 这类值在 `quantize` 时抛
    `InvalidOperation`，会把状态接口与提醒扫描一起打成 500，而用户还能把这份文档
    存进库、再也改不回来。
    """

    if value is None:
        if allow_none:
            return None
        raise ValidationError(f"{path}: 必须是正数")
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        raise ValidationError(f"{path}: 必须是正数")
    try:
        parsed = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{path}: 不是合法的数字 {value!r}") from exc
    if not parsed.is_finite() or parsed <= 0:
        raise ValidationError(f"{path}: 必须是正数，收到 {value!r}")
    if parsed > maximum:
        raise ValidationError(f"{path}: 不能超过 {text_of(maximum)}，收到 {value!r}")
    return parsed


def _decimal_or_none(value: object) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def _bounded_int(value: object, path: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{path}: 必须是整数")
    if value < minimum or value > maximum:
        raise ValidationError(f"{path}: 必须在 {minimum} 到 {maximum} 之间，收到 {value}")
    return value


def _bool(value: object, path: str) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{path}: 必须是布尔值")
    return value


def _step(period: str) -> timedelta:
    return timedelta(seconds=Timeframe.parse(period).seconds)


def _floor(moment: datetime, step: timedelta) -> datetime:
    seconds = int(step.total_seconds())
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=UTC)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%m-%d %H:%M")


def text_of(value: Decimal) -> str:
    """`Decimal` → 紧凑字符串（`1.50` → `1.5`），避免前端出现两种写法。"""

    return format(value.normalize(), "f")


def _input_text(value: object) -> str:
    """用户填的原文（去首尾空白）：`3.0` 不会缩成 `3`，写入后原样读回。"""

    return str(value).strip()


def fixed_of(value: Decimal, quantum: str = "0.01") -> str:
    """按固定小数位显示；超出上下文精度的值原样给出，不让接口 500。"""

    return format(_quantized(value, Decimal(quantum)), "f")


def _quantized(value: Decimal, quantum: Decimal) -> Decimal:
    """`quantize` 的兜底：位数超过 `Decimal` 上下文精度时不抛异常。

    校验层已经挡住了超大数值，这里再兜一层是因为**库里可能已经有**上一版存进去的
    值：一个坏值不该让状态接口和提醒扫描永久 500，那时用户连改回来的入口都没有。
    """

    try:
        return value.quantize(quantum)
    except InvalidOperation:
        return value
