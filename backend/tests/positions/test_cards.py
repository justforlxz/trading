"""持仓卡片：排序、止损三态、以及「没有行情也保留卡片」。

排序与占比都在后端算完，前端只画。没有行情的持仓必须照样出卡片：整卡消失的话，
用户会以为那条持仓已经平掉了。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core import AccountSnapshot, ExchangePosition, StopOrder
from app.exchange.okx.instruments import parse_instruments
from app.instrument import sync_instruments
from app.positions import (
    account_summary,
    exchange_positions,
    position_cards,
    record_exchange_snapshot,
)
from tests.api.conftest import seed_daily
from tests.exchange.conftest import SPOT_INSTRUMENT, SWAP_INSTRUMENT

CAPTURED_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
#: 推送行自己的时刻：比 REST 行晚 5 秒，与生产里「推送每 5 秒、同步每 5 分钟」一致。
PUSH_CAPTURED_AT = CAPTURED_AT + timedelta(seconds=5)


def _snapshot(equity: str = "1000") -> AccountSnapshot:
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
    pos_id: str,
    *,
    inst_id: str = "AAPL-USDT-SWAP",
    pos_side: str = "long",
    size: str = "8",
    mark_px: str | None = "231.42",
    upl: str | None = "10",
    lever: str | None = "3",
    #: 上游 `margin`：逐仓给值，全仓为空；`None` 表示这一行没有该字段。
    margin: str | None = "604.80",
    #: 上游 `notionalUsd` / `bePx` / `realizedPnl` / `fundingFee` / `fee`。
    notional_usd: str | None = None,
    be_px: str | None = None,
    realized_pnl: str | None = None,
    funding_fee: str | None = None,
    fee: str | None = None,
) -> ExchangePosition:
    return ExchangePosition(
        pos_id=pos_id,
        inst_id=inst_id,
        pos_side=pos_side,
        size=Decimal(size),
        avg_px=Decimal("226.80"),
        mark_px=None if mark_px is None else Decimal(mark_px),
        upl=None if upl is None else Decimal(upl),
        upl_ratio=Decimal("0"),
        lever=None if lever in (None, "") else Decimal(lever),
        mgn_mode="isolated",
        liq_px=None,
        margin=None if margin is None else Decimal(margin),
        notional_usd=None if notional_usd is None else Decimal(notional_usd),
        be_px=None if be_px is None else Decimal(be_px),
        realized_pnl=None if realized_pnl is None else Decimal(realized_pnl),
        funding_fee=None if funding_fee is None else Decimal(funding_fee),
        fee=None if fee is None else Decimal(fee),
    )


def _write(
    positions: list[ExchangePosition],
    *,
    stops: list[StopOrder] | None = None,
    captured_at: datetime = CAPTURED_AT,
) -> None:
    record_exchange_snapshot(
        captured_at=captured_at,
        source="okx_rest",
        snapshot=_snapshot(),
        positions=positions,
        stops=stops if stops is not None else [],
        stops_available=stops is not None,
    )


def _push(
    positions: list[ExchangePosition],
    *,
    captured_at: datetime = PUSH_CAPTURED_AT,
) -> None:
    """私有频道推送：账户行与持仓行写在同一时刻，且不带止损列。"""

    record_exchange_snapshot(
        captured_at=captured_at,
        source="okx_ws",
        snapshot=_snapshot(),
        positions=positions,
    )


def _stop(px: str) -> StopOrder:
    return StopOrder(
        inst_id="AAPL-USDT-SWAP",
        order_id="algo-1",
        order_type="conditional",
        side="sell",
        stop_px=Decimal(px),
        pos_side=None,
    )


def test_cards_are_sorted_by_absolute_unrealized_pnl(client: TestClient) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write(
        [
            _position("pos-small", upl="5"),
            _position("pos-big-loss", upl="-30"),
            _position("pos-mid", upl="10"),
        ]
    )

    view = position_cards()

    assert [card.pos_id for card in view.items] == ["pos-big-loss", "pos-mid", "pos-small"]


def test_card_without_market_data_is_kept_with_null_numbers(client: TestClient) -> None:
    """没有行情时卡片仍在，价格与盈亏为空，由界面用骨架占位。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write(
        [
            _position("pos-priced", upl="5"),
            _position(
                "pos-no-quote",
                inst_id="SPCX-USDT-SWAP",
                mark_px=None,
                upl=None,
            ),
        ]
    )

    cards = {card.pos_id: card for card in position_cards().items}

    assert set(cards) == {"pos-priced", "pos-no-quote"}
    pending = cards["pos-no-quote"]
    assert pending.mark_px is None
    assert pending.upl is None
    # 投入来自上游保证金，不依赖行情：没有价格也照样给得出来。
    assert pending.cost == Decimal("604.80")


def test_card_carries_the_upstream_break_even_and_fee_fields(client: TestClient) -> None:
    """AC11 / AC12：保本价、已实现盈亏、资金费与手续费原样进卡片；现货卡片没有它们。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write(
        [
            _position(
                "pos-swap",
                be_px="268.28626814038853",
                realized_pnl="48.46809575530198",
                funding_fee="-4.290873466077551",
                fee="-1.41066032",
            )
        ]
    )

    card = position_cards().items[0]

    assert card.be_px == Decimal("268.28626814038853")
    assert card.realized_pnl == Decimal("48.46809575530198")
    assert card.funding_fee == Decimal("-4.290873466077551")
    assert card.fee == Decimal("-1.41066032")


def test_stop_states_reach_the_cards(client: TestClient) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write(
        [
            _position("pos-with-stop"),
            _position("pos-without-stop"),
        ],
        stops=[
            StopOrder(
                inst_id="AAPL-USDT-SWAP",
                order_id="algo-1",
                order_type="conditional",
                side="sell",
                stop_px=Decimal("220"),
                pos_side=None,
            )
        ],
    )

    # 两条持仓同标的、同向，止损价对两条都成立；用不同标的区分会引入第二个标的定义。
    card = position_cards().items[0]
    assert card.stop_status == "confirmed"
    assert card.stop_px == Decimal("220")
    # 标记价 231.42 → 止损 220，距离 4.935%
    assert float(card.stop_distance_pct) == pytest.approx(4.935, abs=1e-3)


def test_unavailable_stops_are_not_reported_as_missing(client: TestClient) -> None:
    """这次没问到止损：卡片必须显示「未取到」，不是「未挂」。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")])

    card = position_cards().items[0]

    assert card.stop_status == "unavailable"
    assert card.stop_px is None


def test_confirmed_no_stop_is_reported_as_none(client: TestClient) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")], stops=[])

    card = position_cards().items[0]

    assert card.stop_status == "none"


def test_a_newer_push_keeps_the_synced_stop_state(client: TestClient) -> None:
    """AC1 回归：推送行比 REST 行新，也不能把「问过、确认没有」改回「未取到」。

    生产里推送每 5 秒写一条自己的 `captured_at`，REST 每 5 分钟才写一条，两者几乎
    不会落在同一时刻。卡片如果取「最新一行」，读到的永远是推送行。
    """

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1", upl="10")], stops=[])
    _push([_position("pos-1", upl="11")])

    card = position_cards().items[0]

    assert card.stop_status == "none"
    assert card.stop_px is None
    assert card.upl == Decimal("11")
    response = client.get("/api/positions/cards")
    assert response.status_code == 200
    assert response.json()["items"][0]["stop_status"] == "none"


def test_a_newer_push_keeps_a_confirmed_stop_price(client: TestClient) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")], stops=[_stop("220")])
    _push([_position("pos-1", mark_px="232.00")])

    card = position_cards().items[0]

    assert card.stop_status == "confirmed"
    assert card.stop_px == Decimal("220")


def test_a_position_never_synced_with_stops_stays_unavailable(client: TestClient) -> None:
    """AC2：只有推送行时不能说成「没设止损」——推送从来不问止损。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _push([_position("pos-1")])

    card = position_cards().items[0]

    assert card.stop_status == "unavailable"
    assert card.stop_px is None


def test_a_later_sync_replaces_the_earlier_stop_answer(client: TestClient) -> None:
    """取「最近一条有结论的行」：后来的同步说没有止损，就按后来的算。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")], stops=[_stop("220")])
    _push([_position("pos-1")])
    _write(
        [_position("pos-1")],
        stops=[],
        captured_at=PUSH_CAPTURED_AT + timedelta(minutes=5),
    )

    card = position_cards().items[0]

    assert card.stop_status == "none"
    assert card.stop_px is None


def test_exchange_positions_view_reads_the_same_stop_answer(client: TestClient) -> None:
    """`/api/positions/exchange` 与风险层读同一份止损结论，不另立一套口径。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")], stops=[])
    _push([_position("pos-1")])

    item = exchange_positions().items[0]

    assert item.stop_status == "none"


def test_cost_is_the_swap_margin(client: TestClient) -> None:
    """合约的「投入」是保证金（上游 `margin`），不是名义价值。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1", size="8")])

    card = position_cards().items[0]

    assert card.cost == Decimal("604.80")


def test_push_without_stop_data_keeps_the_synced_stop_state(client: TestClient) -> None:
    """私有频道推送不携带止损：它既不能抹掉「确认无止损」，也不能抹掉「已设止损」。

    推送与 REST 同步会落在同一个 `(account_id, pos_id, captured_at)` 上，所以只要
    推送无条件写止损列，页面上就永远只剩「未取到」。
    """

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")], stops=[])
    assert position_cards().items[0].stop_status == "none"

    record_exchange_snapshot(
        captured_at=CAPTURED_AT,
        source="okx_ws",
        positions=[_position("pos-1", upl="11")],
    )

    card = position_cards().items[0]
    assert card.stop_status == "none"
    assert card.upl == Decimal("11")


def test_push_without_stop_data_keeps_a_confirmed_stop_price(client: TestClient) -> None:
    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write(
        [_position("pos-1")],
        stops=[
            StopOrder(
                inst_id="AAPL-USDT-SWAP",
                order_id="algo-1",
                order_type="conditional",
                side="sell",
                stop_px=Decimal("220"),
                pos_side=None,
            )
        ],
    )

    record_exchange_snapshot(
        captured_at=CAPTURED_AT,
        source="okx_ws",
        positions=[_position("pos-1", mark_px="232.00")],
    )

    card = position_cards().items[0]
    assert card.stop_status == "confirmed"
    assert card.stop_px == Decimal("220")
    assert card.mark_px == Decimal("232.00")


def test_used_margin_comes_from_the_position_margin_field(client: TestClient) -> None:
    """AC9：已用保证金取上游各持仓的 `margin`，不是 `Σ(名义 ÷ 杠杆)`。

    这条持仓上游 `margin` 是 604.80，本地按名义折算会得到 1851.36 ÷ 3 = 617.12；
    真实账户上两者差 9.06（169.10 vs 160.04），页面会与 OKX 对不上。
    """

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1")])

    view = account_summary()

    assert view.margin_used == Decimal("604.80")
    assert view.margin_usage_pct == Decimal("60.48")
    assert view.margin_usage_floor is False


def test_notional_comes_from_the_upstream_notional_usd(client: TestClient) -> None:
    """AC10：名义价值取上游 `notionalUsd`，不再自己算 `数量 × 标记价`。

    真实账户上两者不相等（1600.37 vs 1600.29）：本地算出来的数一旦与 OKX 不同，
    页面上「持仓市值」和风险页「名义敞口」就会各说各话。
    """

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-1", notional_usd="1600.37")])

    view = account_summary()

    assert view.position_notional == Decimal("1600.37")
    assert view.gross_notional == Decimal("1600.37")
    assert view.net_notional == Decimal("1600.37")


def test_cross_margin_position_falls_back_to_notional_over_leverage(
    client: TestClient,
) -> None:
    """全仓模式上游不下发 `margin`：退回 `名义 ÷ 杠杆`，并把合计标成下限（≥）。"""

    sync_instruments(parse_instruments([SWAP_INSTRUMENT]))
    _write([_position("pos-cross", margin=None)])

    view = account_summary()

    assert view.margin_used == Decimal("617.12")
    assert view.margin_usage_floor is True


def test_spot_and_manual_positions_do_not_occupy_margin(client: TestClient) -> None:
    """现货全额买入、手动持仓只是本地账本：两者对已用保证金贡献 0。

    现货没有 `margin` 字段，拿 `名义 ÷ 1` 顶上会把占用率抬到远高于交易所口径的数。
    这条现货行与真实快照同形（`mark_px` 为空），名义价值由库里最近的收盘价兜底——
    「不占保证金」不等于「不计入持仓市值」。
    """

    sync_instruments(parse_instruments([SPOT_INSTRUMENT, SWAP_INSTRUMENT]))
    # 持仓市值与手动持仓的价值都按最新收盘价折算，先把行情落到库里。
    seed_daily("XAAPL-USDT", ["100"])
    seed_daily("AAPL-USDT-SWAP", ["100"])
    record_exchange_snapshot(
        captured_at=CAPTURED_AT,
        source="okx_rest",
        snapshot=_snapshot("1000"),
        positions=[_position("pos-spot", inst_id="XAAPL-USDT", mark_px=None, margin=None)],
    )
    created = client.post(
        "/api/manual-positions",
        json={
            "inst_id": "AAPL-USDT-SWAP",
            "side": "long",
            "quantity": "2",
            "avg_cost": "100",
            "idempotency_key": "spot-margin-1",
        },
    )
    assert created.status_code == 201, created.text

    view = account_summary()

    assert view.margin_used == Decimal("0")
    assert view.margin_usage_floor is False
    # 现货 8 × 100 = 800、手动持仓 2 × 100 = 200：两条都进持仓市值，只有保证金是 0。
    assert view.position_notional == Decimal("1000")
    assert view.notional_status == "exact"
