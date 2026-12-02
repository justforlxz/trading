"""自选异动规则的编排层：读设置里的规则文档、读 `candles`、产出提醒与状态。

只用已落库的 K 线：扫描不触发同步，状态接口也不触发同步（读就是读）。规则由
`app.alerts.notify_rules` 的纯函数校验与换算，本模块只负责取数与事务边界。

## 触发时机

行情调度的每个 tick 调一次 `scan_notify_rules`。判定的窗口是**最新一根已收盘的
K 线**，因此 5 分钟周期最多晚一分钟被发现，不会漏；同一根窗口重复评估由去重键
（标的 + 规则 + 窗口起点 + 方向）挡住，数据库唯一约束是最终保证。

## 冷却

冷却按「标的 + 规则」判：窗口内已经产生过一条就跳过这一根，不是靠去重键——去重键
带窗口起点，每根都不一样，挡不住「每 5 分钟响一次」。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.alerts.model import AlertEventRow
from app.alerts.notify_rules import (
    PERIOD_SOURCE_BAR,
    NotifyRule,
    PeriodState,
    fixed_of,
    metric_pct,
    period_lookback,
    period_state,
    resolved_rules,
    text_of,
    threshold_pct,
    trigger_candidate,
)
from app.alerts.rules import AlertCandidate, atr_pct
from app.alerts.service import ScanResult, record_candidates
from app.core import Bar, Clock, SystemClock
from app.db import session_scope
from app.market import load_candles
from app.settings import load_settings
from app.watchlist import tracked_instruments

__all__ = [
    "InstrumentAtrView",
    "NotifyRuleStatusView",
    "PeriodReadinessView",
    "RuleStatusView",
    "notify_rule_status",
    "scan_notify_rules",
]

DAILY_BAR = "1d"
#: 日线回看长度：ATR 用已收盘日线算，跨过一年就够任何 `atr_period`（上限 200）。
DAILY_LOOKBACK_DAYS = 400
_HUNDRED = Decimal(100)


@dataclass(frozen=True, slots=True)
class InstrumentAtrView:
    """一个自选标的的 ATR 现状：「自动阈值」表的一行。"""

    inst_id: str
    last_close: str | None
    atr: str | None
    atr_pct: str | None
    equivalent_pct: str | None
    daily_bars: int
    daily_last_bar: str | None
    state: str


@dataclass(frozen=True, slots=True)
class PeriodReadinessView:
    """某标的某周期的判定就绪状态：哪些周期有数据、下一根什么时候收盘。"""

    inst_id: str
    period: str
    state: str
    window_start: datetime | None
    window_end: datetime | None
    next_close_at: datetime | None


@dataclass(frozen=True, slots=True)
class RuleStatusView:
    """某标的某条生效规则：详情页「异动提醒」表的一行，也是状态口径的唯一出处。"""

    inst_id: str
    rule: NotifyRule
    threshold_pct: str | None
    threshold_state: str
    metric_pct: str | None
    period_state: str
    window_start: datetime | None
    window_end: datetime | None
    next_close_at: datetime | None


@dataclass(frozen=True, slots=True)
class NotifyRuleStatusView:
    auto_threshold: bool
    atr_period: int
    atr_multiple: str
    instruments: tuple[InstrumentAtrView, ...]
    periods: tuple[PeriodReadinessView, ...]
    rules: tuple[RuleStatusView, ...]


def notify_rule_status(*, clock: Clock | None = None) -> NotifyRuleStatusView:
    """规则文档 + 每个自选标的的 ATR + 每条生效规则的阈值与就绪状态。

    一次读齐：日线、判定周期 K 线都按「标的 + 周期」缓存，规则再多也不重复查库。
    """

    moment = _moment(clock)
    document = _document()
    atr_period = _atr_period(document)
    auto_threshold = _auto_threshold(document)
    default_multiple = Decimal(str(document.get("atr_multiple", "1.5")))
    instruments: list[InstrumentAtrView] = []
    readiness: list[PeriodReadinessView] = []
    rows: list[RuleStatusView] = []
    for symbol in _symbols():
        daily = _daily_bars(symbol, moment)
        atr = atr_pct(daily, atr_period) if daily else None
        last_close = daily[-1].close if daily else None
        instruments.append(
            InstrumentAtrView(
                inst_id=symbol,
                last_close=None if last_close is None else fixed_of(last_close),
                atr=(
                    None
                    if atr is None or last_close is None
                    else fixed_of(atr * last_close / _HUNDRED, "0.0001")
                ),
                atr_pct=None if atr is None else fixed_of(atr),
                equivalent_pct=None if atr is None else fixed_of(atr * default_multiple),
                daily_bars=len(daily),
                daily_last_bar=None if not daily else daily[-1].open_time.date().isoformat(),
                state="no_daily" if atr is None else "ok",
            )
        )
        periods: dict[str, PeriodState] = {}
        for rule in resolved_rules(document, symbol):
            state = periods.get(rule.period)
            if state is None:
                state = period_state(
                    rule.period, _period_bars(symbol, rule.period, moment), now=moment
                )
                periods[rule.period] = state
                readiness.append(
                    PeriodReadinessView(
                        inst_id=symbol,
                        period=rule.period,
                        state=state.state,
                        window_start=None if state.window is None else state.window.start,
                        window_end=None if state.window is None else state.window.end,
                        next_close_at=state.next_close_at,
                    )
                )
            window = state.window
            threshold = threshold_pct(rule, atr, auto_threshold=auto_threshold)
            metric = None if window is None else metric_pct(window, rule.kind)
            rows.append(
                RuleStatusView(
                    inst_id=symbol,
                    rule=rule,
                    threshold_pct=None if threshold is None else fixed_of(threshold),
                    threshold_state=_threshold_state(rule, threshold, auto_threshold),
                    metric_pct=None if metric is None else fixed_of(metric),
                    period_state=state.state,
                    window_start=None if window is None else window.start,
                    window_end=None if window is None else window.end,
                    next_close_at=state.next_close_at,
                )
            )
    return NotifyRuleStatusView(
        auto_threshold=auto_threshold,
        atr_period=atr_period,
        atr_multiple=text_of(default_multiple),
        instruments=tuple(instruments),
        periods=tuple(readiness),
        rules=tuple(rows),
    )


def scan_notify_rules(*, clock: Clock | None = None) -> ScanResult:
    """评估全部自选标的的异动规则，产出 `watchlist` 提醒。

    这类提醒是**事件**而不是状态：判过期由用户处置（确认 / 忽略）负责，扫描不把它们
    标成 `expired`——否则下一根不再触发时，用户还没来得及看的那条就被静默清掉了。
    """

    moment = _moment(clock)
    document = _document()
    templates = document.get("templates")
    if not isinstance(templates, list) or not templates:
        return ScanResult(created=0, expired=0)
    atr_period = _atr_period(document)
    auto_threshold = _auto_threshold(document)
    planned: list[tuple[AlertCandidate, int]] = []
    for symbol in _symbols():
        rules = [rule for rule in resolved_rules(document, symbol) if rule.enabled]
        if not rules:
            continue
        atr = (
            atr_pct(_daily_bars(symbol, moment), atr_period)
            if auto_threshold and any(rule.threshold_mode == "atr" for rule in rules)
            else None
        )
        by_period: dict[str, list[NotifyRule]] = {}
        for rule in rules:
            by_period.setdefault(rule.period, []).append(rule)
        for period, period_rules in by_period.items():
            state = period_state(period, _period_bars(symbol, period, moment), now=moment)
            # 只有「最新一根已收盘、当前这根还没收盘」才判定；未收盘的窗口不进判定，
            # 同步断流（连续两根没有新数据）时也不拿旧窗口当刚刚发生。
            if state.window is None or state.state != "waiting_close":
                continue
            for rule in period_rules:
                threshold = threshold_pct(rule, atr, auto_threshold=auto_threshold)
                if threshold is None:
                    continue
                candidate = trigger_candidate(symbol, rule, state.window, threshold, moment=moment)
                if candidate is not None:
                    planned.append((candidate, rule.cooldown_minutes))
    if not planned:
        return ScanResult(created=0, expired=0)
    admitted = _without_cooling(planned, moment)
    if not admitted:
        return ScanResult(created=0, expired=0)
    return record_candidates(admitted, moment, clock=clock, scope=frozenset())


def _without_cooling(
    planned: Sequence[tuple[AlertCandidate, int]], moment: datetime
) -> list[AlertCandidate]:
    """按「标的 + 规则」去掉冷却窗口内已经响过的候选。

    冷却窗口内被挡住的候选不写库也不发通知——「十分钟内只提醒一次」正是用户设置的
    效果，不是失败。一次查询取齐所有相关规则的最近一次触发时刻。
    """

    rule_ids = sorted({candidate.rule_id for candidate, _ in planned})
    widest = max((minutes for _, minutes in planned if minutes > 0), default=0)
    if widest == 0:
        return [candidate for candidate, _ in planned]
    with session_scope() as session:
        rows = session.execute(
            select(
                AlertEventRow.instrument_id,
                AlertEventRow.rule_id,
                func.max(AlertEventRow.triggered_at),
            )
            .where(
                AlertEventRow.type == "watchlist",
                AlertEventRow.rule_id.in_(rule_ids),
                AlertEventRow.triggered_at >= moment - timedelta(minutes=widest),
            )
            .group_by(AlertEventRow.instrument_id, AlertEventRow.rule_id)
        ).all()
    last_seen = {(symbol, rule_id): stamp for symbol, rule_id, stamp in rows}
    admitted: list[AlertCandidate] = []
    for candidate, minutes in planned:
        if minutes <= 0:
            admitted.append(candidate)
            continue
        previous = last_seen.get((candidate.instrument_id, candidate.rule_id))
        if previous is not None and previous > moment - timedelta(minutes=minutes):
            continue
        admitted.append(candidate)
    return admitted


def _document() -> Mapping[str, object]:
    document = load_settings().notify_rules
    return document if isinstance(document, Mapping) else {}


def _auto_threshold(document: Mapping[str, object]) -> bool:
    """自动阈值开关；缺省为开（与默认文档一致）。"""

    value = document.get("auto_threshold", True)
    return value if isinstance(value, bool) else True


def _threshold_state(rule: NotifyRule, threshold: Decimal | None, auto_threshold: bool) -> str:
    """阈值状态：`ok` 可判定；`disabled` 是用户关掉了自动阈值；`no_atr` 是没有日线。"""

    if threshold is not None:
        return "ok"
    if rule.threshold_mode == "atr" and not auto_threshold:
        return "disabled"
    return "no_atr"


def _atr_period(document: Mapping[str, object]) -> int:
    value = document.get("atr_period", 20)
    return value if isinstance(value, int) and not isinstance(value, bool) else 20


def _symbols() -> list[str]:
    return [instrument.symbol for instrument in tracked_instruments()]


def _daily_bars(symbol: str, moment: datetime) -> list[Bar]:
    """已收盘日线，只保留最新一根所在来源的行（换源后旧行留着会算出假跳空）。"""

    return _newest_source(
        load_candles(symbol, DAILY_BAR, start=moment - timedelta(days=DAILY_LOOKBACK_DAYS))
    )


def _newest_source(bars: list[Bar]) -> list[Bar]:
    """只留最新一根所在来源的行，按 `open_time` 升序；空序列原样返回。"""

    if not bars:
        return []
    newest = max(bars, key=_bar_key)
    return sorted((bar for bar in bars if bar.source == newest.source), key=_bar_key)


def _period_bars(symbol: str, period: str, moment: datetime) -> list[Bar]:
    """判定周期的 K 线，只保留最新一根所在来源的行。

    换过数据源后旧来源的行还留在 `candles` 里；两个来源的日内行混在一起，`4h` 的
    「四根首尾相接」永远凑不齐，整段判定会静默失效。与 `_daily_bars` 同一条口径。
    """

    return _newest_source(
        load_candles(
            symbol,
            PERIOD_SOURCE_BAR[period],
            start=moment - period_lookback(period),
        )
    )


def _bar_key(bar: Bar) -> datetime:
    return bar.open_time


def _moment(clock: Clock | None) -> datetime:
    return (clock or SystemClock()).now().astimezone(UTC).replace(microsecond=0)
