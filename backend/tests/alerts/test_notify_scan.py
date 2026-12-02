"""自选异动规则的落库与状态：只有收盘窗口才判定、冷却、无数据/无日线的降级。

纯判定在 `tests/alerts/test_notify_rules.py`；这里验证「接了数据库之后」的承诺：
同一根窗口只落一条、bar 收盘前不判定、冷却窗口内不重复、状态接口如实报告缺数据。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.alerts import (
    AlertEventRow,
    normalize_document,
    notify_rule_status,
    scan_notify_rules,
)
from app.core import Bar, Timeframe
from app.db import session_scope
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.settings import save_settings
from app.watchlist import add_item
from tests.factories.instruments import make_swap_ref

SYMBOL = "AAPL-USDT-SWAP"
BARE = "MSFT-USDT-SWAP"
#: 判定窗口的起点：所有 seeded K 线都从这里往后排。
START = datetime(2026, 12, 1, 11, 0, tzinfo=UTC)
FIVE = timedelta(minutes=5)


class _FixedClock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


def _swap(inst_id: str) -> None:
    sync_instruments([make_swap_ref(inst_id=inst_id)])


def _candle(
    bar: str,
    open_time: datetime,
    *,
    open_: str,
    high: str,
    low: str,
    close: str,
    inst_id: str = SYMBOL,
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
        confirm=True,
        source="okx",
    )


def _seed_5m(moves: list[tuple[str, str]]) -> None:
    """按给定（开盘, 收盘）写一串已收盘 5m K 线；高低价取两者的极值。"""

    rows = []
    for index, (open_, close) in enumerate(moves):
        high = max(Decimal(open_), Decimal(close))
        low = min(Decimal(open_), Decimal(close))
        rows.append(
            _candle(
                "5m",
                START + FIVE * index,
                open_=open_,
                high=str(high),
                low=str(low),
                close=close,
            )
        )
    upsert_candles(rows)


def _seed_daily(closes: list[str], *, high: str = "101", low: str = "99") -> None:
    rows = [
        _candle(
            "1d",
            datetime(2026, 10, 1, tzinfo=UTC) + timedelta(days=index),
            open_=close,
            high=high,
            low=low,
            close=close,
        )
        for index, close in enumerate(closes)
    ]
    upsert_candles(rows)


def _rule_document(*, period: str = "5m", threshold: str = "3", cooldown: int = 10) -> dict:
    """一条手动阈值规则：只判定 `period`、阈值 `threshold`%，冷却 `cooldown` 分钟。"""

    return normalize_document(
        {
            "auto_threshold": True,
            "atr_period": 2,
            "atr_multiple": "1.5",
            "templates": [
                {
                    "id": "t1",
                    "kind": "change_pct",
                    "period": period,
                    "direction": "both",
                    "threshold_mode": "absolute",
                    "absolute": threshold,
                    "channels": ["browser"],
                    "cooldown_minutes": cooldown,
                    "enabled": True,
                }
            ],
            "overrides": {},
        }
    )


def _alerts() -> list[AlertEventRow]:
    with session_scope() as session:
        return list(session.scalars(select(AlertEventRow).order_by(AlertEventRow.triggered_at)))


def _tracked(symbol: str = SYMBOL) -> None:
    _swap(symbol)
    _seed_5m([("100", "100"), ("100", "100")])
    add_item(symbol)


def test_a_closed_window_crossing_the_threshold_creates_one_alert() -> None:
    """AC5：真实窗口收盘后落一条 `type=watchlist`，载荷带窗口起止时间与幅度。"""

    _tracked()
    _seed_5m([("100", "110")])
    save_settings(notify_rules=_rule_document())

    result = scan_notify_rules(clock=_FixedClock(START + FIVE + timedelta(seconds=30)))

    assert result.created == 1
    rows = _alerts()
    assert len(rows) == 1
    row = rows[0]
    assert row.type == "watchlist"
    assert row.instrument_id == SYMBOL
    assert row.rule_id == "watchlist_rule_t1"
    payload = row.payload_json
    assert '"window_start": "2026-12-01T11:00:00Z"' in payload
    assert '"window_end": "2026-12-01T11:05:00Z"' in payload
    assert '"metric_pct": "10.00"' in payload


def test_the_same_window_is_recorded_once() -> None:
    """重复评估同一根已收盘窗口不会产生第二条（去重键带窗口起点）。"""

    _tracked()
    _seed_5m([("100", "110")])
    save_settings(notify_rules=_rule_document())

    moment = START + FIVE + timedelta(seconds=30)
    assert scan_notify_rules(clock=_FixedClock(moment)).created == 1
    assert scan_notify_rules(clock=_FixedClock(moment + timedelta(seconds=20))).created == 0
    assert len(_alerts()) == 1


def test_an_unclosed_bar_is_never_judged() -> None:
    """AC6：这根 5m bar 还没收盘时什么也不产生；一收盘就立刻判定。"""

    _tracked()
    _seed_5m([("100", "110")])
    save_settings(notify_rules=_rule_document())

    inside = START + timedelta(minutes=2)
    assert scan_notify_rules(clock=_FixedClock(inside)).created == 0
    assert _alerts() == []

    at_close = START + FIVE
    assert scan_notify_rules(clock=_FixedClock(at_close)).created == 1
    assert len(_alerts()) == 1


def test_the_cooldown_suppresses_the_next_window() -> None:
    """AC7：同标的同规则 10 分钟内只产生一条；过了冷却才允许下一条。"""

    _tracked()
    _seed_5m([("100", "110"), ("110", "121"), ("121", "133.1")])
    save_settings(notify_rules=_rule_document())

    first = START + FIVE
    second = START + FIVE * 2
    third = START + FIVE * 3

    assert scan_notify_rules(clock=_FixedClock(first)).created == 1
    assert scan_notify_rules(clock=_FixedClock(second)).created == 0
    assert scan_notify_rules(clock=_FixedClock(third)).created == 1
    assert [row.triggered_at for row in _alerts()] == [first, third]


def test_a_zero_cooldown_keeps_every_window() -> None:
    _tracked()
    _seed_5m([("100", "110"), ("110", "121")])
    save_settings(notify_rules=_rule_document(cooldown=0))

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 1
    assert scan_notify_rules(clock=_FixedClock(START + FIVE * 2)).created == 1
    assert len(_alerts()) == 2


def test_a_disabled_rule_produces_nothing() -> None:
    _tracked()
    _seed_5m([("100", "110")])
    document = _rule_document()
    document["templates"][0]["enabled"] = False
    save_settings(notify_rules=document)

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 0


def test_a_symbol_without_5m_data_is_skipped_and_reported() -> None:
    """MUST：`candles` 里没有该周期数据时跳过该标的，并在状态接口里说明。"""

    _swap(SYMBOL)
    _seed_daily(["100"] * 4)
    add_item(SYMBOL)
    save_settings(notify_rules=_rule_document())

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 0

    status = notify_rule_status(clock=_FixedClock(START + FIVE))
    row = next(item for item in status.rules if item.inst_id == SYMBOL)
    assert row.period_state == "no_data"
    assert row.metric_pct is None


def test_the_status_view_reports_atr_and_equivalent_magnitude() -> None:
    """AC2 的口径：ATR = 2（手算：每根高低差 101-99），占比 2%，1.5 倍即 3%。"""

    _swap(SYMBOL)
    _seed_daily(["100"] * 4)
    _seed_5m([("100", "101")])
    add_item(SYMBOL)
    save_settings(notify_rules=_rule_document(threshold="1"))

    status = notify_rule_status(clock=_FixedClock(START + FIVE))

    atr = next(item for item in status.instruments if item.inst_id == SYMBOL)
    assert (atr.atr, atr.atr_pct, atr.equivalent_pct) == ("2.0000", "2.00", "3.00")
    assert atr.daily_bars == 4
    assert atr.daily_last_bar == "2026-10-04"
    assert atr.state == "ok"


def test_a_symbol_without_daily_bars_is_flagged_and_does_not_block_others() -> None:
    """AC3：无日线的标的 `atr` 模式给不出阈值，界面要能区分，且不影响其它标的。"""

    for symbol in (SYMBOL, BARE):
        _swap(symbol)
        add_item(symbol)
    _seed_daily(["100"] * 4)
    _seed_5m([("100", "101")])
    document = normalize_document(
        {
            "auto_threshold": True,
            "atr_period": 2,
            "atr_multiple": "1.5",
            "templates": [
                {
                    "id": "t1",
                    "kind": "change_pct",
                    "period": "5m",
                    "direction": "both",
                    "threshold_mode": "atr",
                    "atr_multiple": "1.5",
                    "absolute": None,
                    "channels": ["browser"],
                    "cooldown_minutes": 10,
                    "enabled": True,
                }
            ],
            "overrides": {},
        }
    )
    save_settings(notify_rules=document)

    status = notify_rule_status(clock=_FixedClock(START + FIVE))

    bare = next(item for item in status.instruments if item.inst_id == BARE)
    assert bare.state == "no_daily"
    assert (bare.atr, bare.atr_pct, bare.equivalent_pct) == (None, None, None)

    bare_rule = next(item for item in status.rules if item.inst_id == BARE)
    assert bare_rule.threshold_state == "no_atr"
    assert bare_rule.threshold_pct is None

    good_rule = next(item for item in status.rules if item.inst_id == SYMBOL)
    assert good_rule.threshold_state == "ok"
    assert good_rule.threshold_pct == "3.00"


def test_the_auto_threshold_switch_stops_atr_rules() -> None:
    """关掉自动阈值后 `atr` 模式的规则不判定，状态里说清楚是「关掉了」而不是「没日线」。"""

    _tracked()
    _seed_daily(["100"] * 4)
    _seed_5m([("100", "110")])
    document = normalize_document(
        {
            "auto_threshold": False,
            "atr_period": 2,
            "atr_multiple": "1.5",
            "templates": [
                {
                    "id": "t1",
                    "kind": "change_pct",
                    "period": "5m",
                    "direction": "both",
                    "threshold_mode": "atr",
                    "atr_multiple": "1.5",
                    "absolute": None,
                    "channels": ["browser"],
                    "cooldown_minutes": 10,
                    "enabled": True,
                }
            ],
            "overrides": {},
        }
    )
    save_settings(notify_rules=document)

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 0

    status = notify_rule_status(clock=_FixedClock(START + FIVE))
    row = next(item for item in status.rules if item.inst_id == SYMBOL)
    assert row.threshold_state == "disabled"
    assert row.threshold_pct is None


def test_the_auto_threshold_switch_leaves_manual_rules_alone() -> None:
    """手填百分比的规则不需要 ATR，关掉自动阈值也要照常判定。"""

    _tracked()
    _seed_5m([("100", "110")])
    document = _rule_document()
    document["auto_threshold"] = False
    save_settings(notify_rules=document)

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 1


def test_no_templates_means_no_scan_at_all() -> None:
    """默认文档是空规则表：扫描不做任何事，不会凭空产生提醒。"""

    _tracked()
    _seed_5m([("100", "110")])

    assert scan_notify_rules(clock=_FixedClock(START + FIVE)).created == 0


def test_the_four_hour_rule_reads_hourly_candles() -> None:
    """`4h` 由四根连续的 `1h` 合成：一次翻越正好在四小时窗口收盘时被判。"""

    _swap(SYMBOL)
    _seed_5m([("100", "100")])
    add_item(SYMBOL)
    upsert_candles(
        [
            _candle(
                "1h",
                datetime(2026, 12, 1, 8, 0, tzinfo=UTC) + timedelta(hours=index),
                open_="100",
                high="102",
                low="99",
                close="101",
            )
            for index in range(3)
        ]
        + [
            _candle(
                "1h",
                datetime(2026, 12, 1, 11, 0, tzinfo=UTC),
                open_="101",
                high="121",
                low="100",
                close="120",
            )
        ]
    )
    save_settings(notify_rules=_rule_document(period="4h", threshold="3"))

    result = scan_notify_rules(clock=_FixedClock(datetime(2026, 12, 1, 12, 1, tzinfo=UTC)))

    assert result.created == 1
    row = _alerts()[0]
    assert '"window_start": "2026-12-01T08:00:00Z"' in row.payload_json
    assert '"window_end": "2026-12-01T12:00:00Z"' in row.payload_json
