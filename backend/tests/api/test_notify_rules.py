"""自选异动规则端点：整份读写、非法输入的 400 口径、覆盖语义与状态视图。

AC 对应的断言：

- AC1：`PUT` 写入后原样读回；非法输入返回 400 并指出是哪一项。
- AC3：无日线标的的 `atr` 模式给出「无法自动阈值」，其它标的不受影响。
- AC4：覆盖阈值后周期与渠道仍继承模板；删掉覆盖恢复模板值。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from fastapi.testclient import TestClient

from app.core import Bar, Timeframe
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.settings import save_settings
from app.watchlist import add_item
from tests.factories.instruments import make_swap_ref

SYMBOL = "AAPL-USDT-SWAP"
BARE = "MSFT-USDT-SWAP"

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


def _seed_watchlist(*symbols: str, with_daily: bool = True) -> None:
    """把标的加进自选；`with_daily` 为真时各写四根日线（手算 ATR = 2，占比 2%）。"""

    sync_instruments([make_swap_ref(inst_id=symbol) for symbol in symbols])
    if not with_daily:
        for symbol in symbols:
            add_item(symbol)
        return
    for symbol in symbols:
        upsert_candles(
            [
                _bar(
                    "1d",
                    datetime(2026, 10, 1, tzinfo=UTC) + timedelta(days=index),
                    open_="100",
                    high="101",
                    low="99",
                    close="100",
                    inst_id=symbol,
                )
                for index in range(4)
            ]
        )
        add_item(symbol)


def test_put_then_get_returns_the_same_document(client: TestClient) -> None:
    """AC1：写入后原样读回（含覆盖只带给出的键这一点）。"""

    document = _document(
        overrides={
            "ASTS-USDT-SWAP": [
                {"template_id": "t1", "threshold_mode": "absolute", "absolute": "3.0"}
            ]
        }
    )

    written = client.put("/api/notify-rules", json=document)
    assert written.status_code == 200, written.text
    assert written.json() == document

    read_back = client.get("/api/notify-rules")
    assert read_back.status_code == 200
    assert read_back.json() == document


def test_the_default_document_is_an_empty_rule_table(client: TestClient) -> None:
    body = client.get("/api/notify-rules").json()

    assert body == {
        "auto_threshold": True,
        "atr_period": 20,
        "atr_multiple": "1.5",
        "templates": [],
        "overrides": {},
    }


def test_an_unknown_period_returns_400_naming_the_item(client: TestClient) -> None:
    response = client.put(
        "/api/notify-rules", json=_document(templates=[{**TEMPLATE, "period": "10m"}])
    )

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "templates[0].period" in detail
    assert "10m" in detail


def test_a_negative_multiple_returns_400(client: TestClient) -> None:
    response = client.put(
        "/api/notify-rules", json=_document(templates=[{**TEMPLATE, "atr_multiple": "-1"}])
    )

    assert response.status_code == 400
    assert "templates[0].atr_multiple" in response.json()["detail"]


def test_an_unknown_template_id_returns_400(client: TestClient) -> None:
    response = client.put(
        "/api/notify-rules",
        json=_document(overrides={"ASTS-USDT-SWAP": [{"template_id": "t9"}]}),
    )

    assert response.status_code == 400
    assert "overrides[ASTS-USDT-SWAP][0].template_id" in response.json()["detail"]


def test_an_absurd_threshold_returns_400_and_keeps_the_status_working(
    client: TestClient,
) -> None:
    """阻断问题回归：`1e30` 这类值必须被 400 挡住。

    放进去之后 `quantize` 会抛 `InvalidOperation`，状态接口与提醒扫描一起 500，
    而用户再也改不回来——所以这里同时断言「拒绝之后状态接口仍然可用」。
    """

    response = client.put(
        "/api/notify-rules",
        json=_document(templates=[{**TEMPLATE, "threshold_mode": "absolute", "absolute": "1e30"}]),
    )

    assert response.status_code == 400
    assert "templates[0].absolute" in response.json()["detail"]
    assert "不能超过" in response.json()["detail"]
    assert client.get("/api/notify-rules/status").status_code == 200


def test_a_legacy_absurd_value_in_the_database_does_not_break_the_status(
    client: TestClient,
) -> None:
    """库里已经存着超大值时，状态接口仍然可用（否则用户连改回来的入口都没有）。

    校验层已经挡住了新写入，这一条兜的是**上一版存进去**的值：格式化与比较都不能抛
    `InvalidOperation`。
    """

    _seed_watchlist(SYMBOL)
    save_settings(
        notify_rules={
            "auto_threshold": True,
            "atr_period": 20,
            "atr_multiple": "1.5",
            "templates": [
                {
                    **TEMPLATE,
                    "threshold_mode": "absolute",
                    "absolute": "1e30",
                }
            ],
            "overrides": {},
        }
    )

    response = client.get("/api/notify-rules/status")

    assert response.status_code == 200
    row = next(item for item in response.json()["rules"] if item["inst_id"] == SYMBOL)
    assert row["threshold_pct"] == "1000000000000000000000000000000"


def test_the_auto_threshold_switch_round_trips_and_reports_disabled(
    client: TestClient,
) -> None:
    """关掉自动阈值：文档原样读回，`atr` 模式的规则在状态里报 `disabled`。"""

    _seed_watchlist(SYMBOL)
    document = _document(auto_threshold=False, atr_period=2)

    assert client.put("/api/notify-rules", json=document).status_code == 200
    assert client.get("/api/notify-rules").json()["auto_threshold"] is False

    body = client.get("/api/notify-rules/status").json()
    assert body["auto_threshold"] is False
    row = next(item for item in body["rules"] if item["inst_id"] == SYMBOL)
    assert row["threshold_state"] == "disabled"
    assert row["threshold_pct"] is None


def test_a_channel_outside_the_registry_returns_400(client: TestClient) -> None:
    response = client.put(
        "/api/notify-rules", json=_document(templates=[{**TEMPLATE, "channels": ["sms"]}])
    )

    assert response.status_code == 400
    assert "templates[0].channels" in response.json()["detail"]


def test_the_status_view_reports_atr_and_the_no_daily_degradation(client: TestClient) -> None:
    """AC2/AC3 的接口口径：ATR 占比与等价幅度由后端算，无日线的标的单列标记。"""

    _seed_watchlist(SYMBOL)
    _seed_watchlist(BARE, with_daily=False)
    client.put("/api/notify-rules", json=_document(atr_period=2))

    body = client.get("/api/notify-rules/status").json()

    assert body["atr_period"] == 2
    assert body["atr_multiple"] == "1.5"

    good = next(row for row in body["instruments"] if row["inst_id"] == SYMBOL)
    assert (good["atr"], good["atr_pct"], good["equivalent_pct"]) == ("2.0000", "2.00", "3.00")
    assert good["state"] == "ok"

    good_rule = next(row for row in body["rules"] if row["inst_id"] == SYMBOL)
    assert good_rule["threshold_pct"] == "3.00"
    assert good_rule["threshold_state"] == "ok"
    assert good_rule["source"] == "inherit"

    bare_rule = next(row for row in body["rules"] if row["inst_id"] == BARE)
    assert bare_rule["threshold_state"] == "no_atr"
    assert bare_rule["threshold_pct"] is None


def test_an_override_replaces_the_threshold_and_keeps_the_rest(client: TestClient) -> None:
    """AC4：三次响应——覆盖后、读回、删除覆盖后恢复模板值。"""

    _seed_watchlist(SYMBOL)
    client.put("/api/notify-rules", json=_document(atr_period=2))

    overridden = _document(
        atr_period=2,
        overrides={
            SYMBOL: [{"template_id": "t1", "threshold_mode": "absolute", "absolute": "3.0"}]
        },
    )
    assert client.put("/api/notify-rules", json=overridden).status_code == 200

    row = next(
        item
        for item in client.get("/api/notify-rules/status").json()["rules"]
        if item["inst_id"] == SYMBOL
    )
    assert row["threshold_mode"] == "absolute"
    assert row["threshold_pct"] == "3.00"
    assert row["period"] == "5m"
    assert row["channels"] == ["telegram", "browser"]
    assert row["source"] == "override"
    assert row["overridden_keys"] == ["threshold_mode", "absolute"]

    restored_document = _document(atr_period=2)
    assert client.put("/api/notify-rules", json=restored_document).status_code == 200

    restored = next(
        item
        for item in client.get("/api/notify-rules/status").json()["rules"]
        if item["inst_id"] == SYMBOL
    )
    assert restored["threshold_mode"] == "atr"
    assert restored["threshold_pct"] == "3.00"  # 1.5 × ATR2% = 3%
    assert restored["source"] == "inherit"
    assert restored["overridden_keys"] == []


def test_listing_pending_alerts_runs_the_watchlist_scan(client: TestClient) -> None:
    """打开提醒列表时也评估异动规则：界面看到的就是当前结果，不靠前端自己触发。"""

    _seed_watchlist(SYMBOL)
    # 判定用的是「最新一根已收盘窗口」，因此这根 5m 必须落在当前时间之前：
    # 固定时刻的 K 线在今天会被当成「数据落后」而跳过，那不是这条用例要验的事。
    moment = datetime.now(UTC).replace(second=0, microsecond=0)
    start = moment - timedelta(minutes=5, seconds=(moment.minute % 5) * 60)
    upsert_candles(
        [
            _bar(
                "5m",
                start,
                open_="100",
                high="110",
                low="100",
                close="110",
            )
        ]
    )
    client.put(
        "/api/notify-rules",
        json=_document(
            templates=[
                {
                    **TEMPLATE,
                    "threshold_mode": "absolute",
                    "absolute": "3",
                    "channels": ["browser"],
                }
            ]
        ),
    )

    items = client.get("/api/alerts", params={"status": "pending", "type": "watchlist"}).json()[
        "items"
    ]

    assert len(items) == 1
    assert items[0]["rule_id"] == "watchlist_rule_t1"
    assert items[0]["payload"]["window_start"] == start.strftime("%Y-%m-%dT%H:%M:%SZ")
