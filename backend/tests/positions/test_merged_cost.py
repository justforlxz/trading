"""单标的合并成本价：现货与永续（以及手动持仓）算成一条加权成本。

图表主图上的成本线只有一个价位，因此同一产品级标的的所有在仓形态必须先合并：

- 现货与永续是同一标的的两种形态（`XAAPL-USDT` 与 `AAPL-USDT-SWAP`），敞口按
  `display_symbol` 合并计入同一个标的（与风险域的集中度口径一致）；
- 永续的张数要先乘合约面值与乘数折成基础币数量，否则「2 股现货 + 2 张合约」会被
  当成两条互不相干的成本；
- 权重是基础币数量，不是名义价值——名义价值随最新价变化，用它加权会让成本线跟着
  行情漂移；
- 没有持仓时返回 `None`，界面上不画线，也不画 0。
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core import AccountSnapshot, ExchangePosition
from app.exchange.okx.instruments import parse_instruments
from app.instrument import sync_instruments
from app.positions import create_manual_position, merged_cost, record_exchange_snapshot
from tests.exchange.conftest import SPOT_INSTRUMENT, SWAP_INSTRUMENT

CAPTURED_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
SPOT_INST_ID = "XAAPL-USDT"
SWAP_INST_ID = "AAPL-USDT-SWAP"
#: 两种形态共用的产品级名字：成本线按它合并。
DISPLAY = "AAPL-USDT"


@pytest.fixture(autouse=True)
def instruments() -> None:
    """现货与永续两条标的都写进标的表：数量单位由标的类别给出。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT, SWAP_INSTRUMENT]))


def _snapshot() -> AccountSnapshot:
    return AccountSnapshot(
        currency="USDT",
        equity=Decimal("1000"),
        available_equity=Decimal("600"),
        cash_balance=Decimal("0"),
        unrealized_pnl=Decimal("0"),
        used_margin=Decimal("0"),
        available_margin=Decimal("600"),
        margin_ratio=Decimal("0"),
    )


def _spot(*, size: str, avg_px: str) -> ExchangePosition:
    return ExchangePosition(
        pos_id=f"{SPOT_INST_ID}:long",
        inst_id=SPOT_INST_ID,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal(avg_px),
        mark_px=None,
        upl=None,
        upl_ratio=None,
        lever=None,
        mgn_mode=None,
        liq_px=None,
        margin=None,
    )


def _swap(*, size: str, avg_px: str) -> ExchangePosition:
    return ExchangePosition(
        pos_id=f"{SWAP_INST_ID}:long",
        inst_id=SWAP_INST_ID,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal(avg_px),
        mark_px=Decimal("231.42"),
        upl=Decimal("10"),
        upl_ratio=Decimal("0.02"),
        lever=Decimal("3"),
        mgn_mode="isolated",
        liq_px=None,
        margin=Decimal("154.28"),
    )


def _write(positions: list[ExchangePosition]) -> None:
    record_exchange_snapshot(
        captured_at=CAPTURED_AT,
        source="okx_rest",
        snapshot=_snapshot(),
        positions=positions,
        stops=[],
        stops_available=True,
    )


def test_spot_only_cost_is_its_average_price(client: TestClient) -> None:
    _write([_spot(size="2", avg_px="300")])

    assert merged_cost(DISPLAY) == Decimal("300")


def test_spot_and_swap_merge_into_one_base_quantity_weighted_cost(client: TestClient) -> None:
    """2 股现货成本 300 + 2 张合约（各 1 股）成本 226.8 → 4 股、均价 263.4。

    只按现货算会得到 300，只按永续算会得到 226.8，两者都不等于合并后的成本线。
    """

    _write([_spot(size="2", avg_px="300"), _swap(size="2", avg_px="226.8")])

    assert merged_cost(DISPLAY) == Decimal("263.4")


def test_position_on_another_product_does_not_move_the_cost(client: TestClient) -> None:
    """别的标的有仓不会参与这个标的的成本合并。"""

    _write([_spot(size="2", avg_px="300")])

    assert merged_cost("BTC-USDT") is None


def test_no_position_has_no_cost(client: TestClient) -> None:
    """没有持仓不给成本价：0 会被读成一个价位。"""

    _write([])

    assert merged_cost(DISPLAY) is None


def test_manual_position_counts_toward_the_same_cost(client: TestClient) -> None:
    """手动持仓也是该标的的实际持有，与交易所仓位一起加权。"""

    _write([_spot(size="2", avg_px="300")])
    create_manual_position(
        inst_id=SPOT_INST_ID,
        side="long",
        quantity=Decimal("2"),
        avg_cost=Decimal("200"),
        stop_px=None,
        leverage=None,
        note=None,
        idempotency_key="manual-cost-1",
    )

    assert merged_cost(DISPLAY) == Decimal("250")


def test_unknown_cost_makes_the_whole_average_unknown(client: TestClient) -> None:
    """现货上游没给成本价（`avg_px` 为 0）时整体未知，不拿已知的那条冒充合并成本。"""

    _write([_spot(size="2", avg_px="0"), _swap(size="2", avg_px="226.8")])

    assert merged_cost(DISPLAY) is None


def test_analysis_payload_carries_the_merged_cost(client: TestClient) -> None:
    """详情页只读 `/analysis` 一个接口：成本线要画在这个响应的数值上。"""

    _write([_spot(size="2", avg_px="300"), _swap(size="2", avg_px="226.8")])

    response = client.get("/api/instruments/XAAPL-USDT/analysis", params={"bar": "1d"})

    assert response.status_code == 200, response.text
    assert response.json()["position_cost_px"] == "263.4"


def test_analysis_payload_has_no_cost_without_positions(client: TestClient) -> None:
    """没有持仓时字段为 `null`：前端据此不画线，也不用 0 占位。"""

    _write([])

    response = client.get("/api/instruments/XAAPL-USDT/analysis", params={"bar": "1d"})

    assert response.status_code == 200, response.text
    assert response.json()["position_cost_px"] is None
