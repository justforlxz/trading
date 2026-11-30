"""持仓读取的字段完整性：推送行不能把同步行的标记价、保证金冲成空白。

根因是两条写入路径的字段完整度不同——私有频道推送每 5 秒写一条、只带 `upl` 等少数
几列，REST 同步每天一次、字段完整。读侧如果整行取最新，就会一直读到最后那条推送行，
于是「同步后正确、刷新就错」（MKACG-1025）。

这里的用例分成三组：

1. 推送行不覆盖同步行的字段，且每个字段各自取最近非空值；
2. 补进来的值带着它自己的时刻与来源，不能冒充最新快照时刻；
3. 读接口在上游不可达时仍能返回完整数据（用户要求的「框架化」落到验收上的样子）。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core import AccountSnapshot, ExchangePosition, StopOrder, UpstreamError
from app.exchange.okx.instruments import parse_instruments
from app.instrument import sync_instruments
from app.positions import (
    account_summary,
    exchange_positions,
    position_cards,
    record_exchange_snapshot,
)
from app.positions import service as positions_service
from tests.exchange.conftest import SPOT_INSTRUMENT, SWAP_INSTRUMENT

#: 一次 REST 同步写下完整字段的时刻。
SYNC_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
#: 私有频道推送的时刻：比同步晚 5 秒，与生产里「推送每 5 秒、同步每 5 分钟以上」一致。
PUSH_AT = SYNC_AT + timedelta(seconds=5)


def _account(equity: str = "1000") -> AccountSnapshot:
    return AccountSnapshot(
        currency="USDT",
        equity=Decimal(equity),
        available_equity=Decimal("600"),
        cash_balance=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        used_margin=Decimal("0"),
        available_margin=Decimal("600"),
        margin_ratio=Decimal("0"),
    )


def _position(
    pos_id: str = "pos-1",
    *,
    inst_id: str = "AAPL-USDT-SWAP",
    size: str = "8",
    avg_px: str = "226.80",
    mark_px: str | None = "231.42",
    upl: str | None = "10",
    upl_ratio: str | None = "0.02",
    lever: str | None = "3",
    margin: str | None = "604.80",
    notional_usd: str | None = "1851.36",
    be_px: str | None = "227.10",
) -> ExchangePosition:
    """一条持仓快照；参数为 `None` 表示「这一行没有该字段」，与推送行一致。"""

    def value(raw: str | None) -> Decimal | None:
        return None if raw is None else Decimal(raw)

    return ExchangePosition(
        pos_id=pos_id,
        inst_id=inst_id,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal(avg_px),
        mark_px=value(mark_px),
        upl=value(upl),
        upl_ratio=value(upl_ratio),
        lever=value(lever),
        mgn_mode=None,
        liq_px=None,
        margin=value(margin),
        notional_usd=value(notional_usd),
        be_px=value(be_px),
        realized_pnl=None,
        funding_fee=None,
        fee=None,
    )


def _push_position(pos_id: str = "pos-1", *, upl: str = "11") -> ExchangePosition:
    """私有频道推送解析出的持仓：只带 `upl`，其余字段上游这次没给。"""

    return _position(
        pos_id,
        mark_px=None,
        upl=upl,
        upl_ratio=None,
        lever=None,
        margin=None,
        notional_usd=None,
        be_px=None,
    )


def _sync(
    positions: list[ExchangePosition],
    *,
    captured_at: datetime = SYNC_AT,
    stops: list[StopOrder] | None = None,
) -> None:
    record_exchange_snapshot(
        captured_at=captured_at,
        source="okx_rest",
        snapshot=_account(),
        positions=positions,
        stops=[] if stops is None else stops,
        stops_available=True,
    )


def _push(positions: list[ExchangePosition], *, captured_at: datetime = PUSH_AT) -> None:
    record_exchange_snapshot(
        captured_at=captured_at,
        source="okx_ws",
        snapshot=_account(),
        positions=positions,
    )


def _stop(px: str = "200") -> StopOrder:
    return StopOrder(
        inst_id="AAPL-USDT-SWAP",
        order_id="algo-1",
        order_type="conditional",
        side="sell",
        stop_px=Decimal(px),
        pos_side=None,
    )


def test_push_rows_do_not_blank_the_fields_written_by_the_sync(client: TestClient) -> None:
    """同步写下完整字段后连推两条推送行，读出来的标记价、保证金、止损都不变。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position()], stops=[_stop()])
    after_sync = exchange_positions().items[0]
    card_after_sync = position_cards().items[0]

    _push([_push_position(upl="11")], captured_at=PUSH_AT)
    _push([_push_position(upl="12")], captured_at=PUSH_AT + timedelta(seconds=5))

    after_push = exchange_positions().items[0]
    card_after_push = position_cards().items[0]

    assert (after_push.mark_px, after_push.margin) == (after_sync.mark_px, after_sync.margin)
    assert (after_push.mark_px, after_push.margin) == (Decimal("231.42"), Decimal("604.80"))
    assert card_after_push.mark_px == card_after_sync.mark_px == Decimal("231.42")
    assert card_after_push.margin == Decimal("604.80")
    assert card_after_push.be_px == Decimal("227.10")
    # 止损只在同步行里：推送连推两条也不能把它读成「未取到」。
    assert after_push.stop_status == "confirmed"
    assert after_push.stop_px == Decimal("200")
    # 推送行携带的字段照样按最新的走。
    assert after_push.upl == Decimal("12")


def test_each_field_takes_its_own_latest_non_null_value(client: TestClient) -> None:
    """一条行带了标记价、另一条带了保证金：各取各的最近非空，不能整行互相覆盖。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position(mark_px="231.42", margin="604.80")])
    _push([_position(mark_px="240.00", margin=None, upl="11", lever=None)])

    item = exchange_positions().items[0]
    card = position_cards().items[0]

    assert item.mark_px == Decimal("240.00")
    assert item.margin == Decimal("604.80")
    # 标记价来自推送行，时刻就是那批快照的时刻，不能退回同步时刻。
    assert card.mark_px_at == PUSH_AT
    assert card.mark_px_source == "okx_ws"


def test_the_borrowed_mark_price_keeps_its_own_timestamp_and_source(
    client: TestClient,
) -> None:
    """补进来的标记价来自同步行时，页面看到的是同步行的时刻与来源。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position(mark_px="231.42")])
    _push([_push_position()])

    card = position_cards().items[0]

    assert card.mark_px == Decimal("231.42")
    assert card.mark_px_at == SYNC_AT
    assert card.mark_px_source == "okx_rest"


def test_margin_used_reads_the_merged_field(client: TestClient) -> None:
    """账户卡的已用保证金跟着合并后的 `margin` 走，不被推送行冲成 0。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position(margin="604.80")])
    _push([_push_position()])

    summary = account_summary()

    assert summary.margin_used == Decimal("604.80")
    assert summary.margin_usage_floor is False


def test_a_closed_position_does_not_come_back_from_history(client: TestClient) -> None:
    """已平仓的持仓不会因为历史行还在窗口里而被读回来。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position("pos-1"), _position("pos-2", mark_px="231.42")])
    _push([_push_position("pos-1")])

    assert [item.pos_id for item in exchange_positions().items] == ["pos-1"]
    assert [card.pos_id for card in position_cards().items] == ["pos-1"]


def test_a_value_older_than_the_lookback_window_is_not_reused(client: TestClient) -> None:
    """窗口外的旧值不再顶上来：读出来的字段为空，由页面显示「未提供」。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position(mark_px="231.42", margin="604.80")])
    _push([_push_position()], captured_at=SYNC_AT + timedelta(days=8))

    card = position_cards().items[0]

    assert card.mark_px is None
    assert card.mark_px_at is None
    assert card.margin is None


# ---------------------------------------------------------------- 上游不可达仍可读


@pytest.fixture
def upstream_down(monkeypatch: pytest.MonkeyPatch) -> None:
    """把上游客户端换成一律抛错：读接口此时必须只靠库里的数据工作。"""

    def boom(**_kwargs: object) -> None:
        raise UpstreamError("上游不可达")

    monkeypatch.setattr(positions_service, "OkxClient", boom)
    monkeypatch.setattr(positions_service, "create_trade_port", boom)


def test_card_read_endpoint_still_returns_complete_data_when_upstream_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position()], stops=[_stop()])
    _push([_push_position()])

    response = client.get("/api/positions/cards")

    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert Decimal(item["mark_px"]) == Decimal("231.42")
    assert Decimal(item["margin"]) == Decimal("604.80")
    assert item["stop_status"] == "confirmed"


def test_exchange_positions_endpoint_still_returns_complete_data_when_upstream_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position()], stops=[_stop()])
    _push([_push_position()])

    response = client.get("/api/positions/exchange")

    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert Decimal(item["mark_px"]) == Decimal("231.42")
    assert Decimal(item["margin"]) == Decimal("604.80")


def test_account_summary_endpoint_still_returns_complete_data_when_upstream_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position()])
    _push([_push_position()])

    response = client.get("/api/account/summary")

    assert response.status_code == 200, response.text
    body = response.json()
    assert Decimal(body["equity"]) == Decimal("1000")
    assert Decimal(body["margin_used"]) == Decimal("604.80")


def test_equity_curve_endpoint_still_returns_data_when_upstream_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    moment = datetime.now(UTC)
    _sync([_position()], captured_at=moment - timedelta(hours=23))
    _sync([_position()], captured_at=moment - timedelta(minutes=10))

    response = client.get("/api/account/equity-curve")

    assert response.status_code == 200, response.text
    assert len(response.json()["points"]) == 2


def test_merged_positions_endpoint_still_returns_data_when_upstream_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position()])
    _push([_push_position()])

    response = client.get("/api/positions")

    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["inst_id"] == "AAPL-USDT-SWAP"
    assert Decimal(item["margin"]) == Decimal("604.80")
    assert Decimal(item["notional"]) == Decimal("1851.36")


def test_spot_card_falls_back_without_touching_upstream_when_it_is_down(
    client: TestClient,
    upstream_down: None,
) -> None:
    """现货缺价时兜底报价也拿不到：卡片照样返回，价格留空而不是整页报错。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT]))
    spot = replace(
        _position(inst_id="XAAPL-USDT", size="5", avg_px="100", mark_px=None, margin=None),
        pos_id="XAAPL-USDT:long",
        notional_usd=None,
    )
    _sync([spot])

    response = client.get("/api/positions/cards")

    assert response.status_code == 200, response.text
    item = response.json()["items"][0]
    assert item["mark_px"] is None
    assert item["mark_px_source"] is None


# ------------------------------------------------- 现货被写坏的推送行（成本价与收益都是 0）
#
# 实测库里 `okx_ws` 的现货行有 507 条把 `avg_px` 与 `upl` 一起写成 `0`（不是 NULL）：
# 私有频道推送拿不到 `openAvgPx` 时按 0 落库，收益 0 只是「没有成本」的算术结果。
# 读侧必须把这对占位 0 当成「没给」，否则现货卡片的成本价与收益永远是 0 / 未提供。


def _broken_push_position(
    pos_id: str,
    *,
    inst_id: str = "XAAPL-USDT",
    size: str = "5",
    upl: str = "0",
) -> ExchangePosition:
    """复现被写坏的推送行：成本价 0、收益 0，其余字段为空。"""

    return ExchangePosition(
        pos_id=pos_id,
        inst_id=inst_id,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal("0"),
        mark_px=None,
        upl=Decimal(upl),
        upl_ratio=None,
        lever=None,
        mgn_mode=None,
        liq_px=None,
        margin=None,
        notional_usd=None,
        be_px=None,
        realized_pnl=None,
        funding_fee=None,
        fee=None,
    )


def _spot(*, avg_px: str = "349.97", upl: str | None = "1.36") -> ExchangePosition:
    return replace(
        _position(
            inst_id="XAAPL-USDT",
            size="5",
            avg_px=avg_px,
            mark_px=None,
            margin=None,
            upl=upl,
            upl_ratio=None,
            lever=None,
            notional_usd=None,
            be_px=None,
        ),
        pos_id="XAAPL-USDT:long",
    )


def test_a_zero_cost_push_row_does_not_blank_the_spot_card(client: TestClient) -> None:
    """推送行把成本价与收益写成 0 时，现货卡片仍读出同步行里的真实成本价与收益。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT]))
    _sync([_spot()])
    _push([_broken_push_position("XAAPL-USDT:long")])

    card = position_cards().items[0]

    assert card.avg_px == Decimal("349.97")
    assert card.upl == Decimal("1.36")
    assert card.cost == Decimal("1749.85")


def test_a_real_zero_profit_is_not_replaced_by_an_older_nonzero(client: TestClient) -> None:
    """成本价已知时的真实 0 收益要保留，不能被更早的非零收益顶替。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT]))
    _sync([_spot(upl="5")])
    _sync([_spot(upl="0")], captured_at=SYNC_AT + timedelta(seconds=1))
    _push([_broken_push_position("XAAPL-USDT:long")])

    card = position_cards().items[0]

    assert card.avg_px == Decimal("349.97")
    assert card.upl == Decimal("0")


def test_a_swap_zero_profit_is_not_treated_as_missing(client: TestClient) -> None:
    """合约的 0 收益是真实读数（成本价非 0），按最近一行取值。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _sync([_position(upl="10")])
    _sync([_position(upl="0")], captured_at=SYNC_AT + timedelta(seconds=1))
    _push([_push_position(upl="0")])

    assert position_cards().items[0].upl == Decimal("0")


def test_a_spot_without_any_cost_keeps_the_cost_unknown(client: TestClient) -> None:
    """一条带真实成本价的行都没有时，成本与收益仍是「未提供」，不编数字。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT]))
    _push([_broken_push_position("XAAPL-USDT:long")])

    card = position_cards().items[0]

    assert card.avg_px == Decimal("0")
    assert card.cost is None
    assert card.upl is None


# ------------------------------------------------- 写路径：不再跟着每 5 秒算账户视图


def test_the_push_write_path_can_skip_the_account_view(client: TestClient) -> None:
    """推送写库用 `include_view=False`：行照写，但不为丢弃的返回值跑一次合并与今日盈亏。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))

    view = record_exchange_snapshot(
        captured_at=SYNC_AT,
        source="okx_ws",
        snapshot=_account(),
        positions=[_position()],
        include_view=False,
    )

    assert view is None
    # 行确实写进去了：写库与算视图是两件事。
    assert account_summary().captured_at == SYNC_AT
    assert [item.pos_id for item in exchange_positions().items] == ["pos-1"]


def test_the_push_writer_reloads_the_merged_position_values(client: TestClient) -> None:
    """推送进程写库前的内存持仓来自合并后的读结果，写回去的不再是占位 0。

    `_exchange_position_from_view` 是字段一一对应的还原，因此这里只需验证加载进来的
    持仓已经是真值：成本价与收益都取自同步行，而不是最新那条占位 0 的推送行。
    """

    import asyncio

    from app.stream import StreamHub

    sync_instruments(parse_instruments([SPOT_INSTRUMENT]))
    _sync([_spot()])
    _push([_broken_push_position("XAAPL-USDT:long")])

    hub = StreamHub(
        quote_loader=lambda _ids: [],
        account_loader=account_summary,
        positions_loader=exchange_positions,
        persist_snapshot=lambda **_kwargs: None,
        public_factory=lambda _on_status: None,
        candle_factory=lambda _on_status: None,
        credentials_configured=lambda: False,
    )
    asyncio.run(hub._ensure_private_state_loaded())

    loaded = hub._positions["XAAPL-USDT:long"]

    assert loaded.avg_px == Decimal("349.97")
    assert loaded.upl == Decimal("1.36")
