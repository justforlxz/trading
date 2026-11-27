"""现货持仓的卡片：标记价从最近一根 K 线或公共 ticker 补、尘埃只在卡片列表里隐藏。

MKACG-1015 的现象是「15 张卡片只有 1 张有数据」：14 条现货余额的 `mark_px` 为空，
名义价值全算不出来，界面只能显示骨架；其中大半还是名义价值不到 1 分钱的尘埃。功能
检测又补了一条：K 线只覆盖自选/订阅，长尾持仓一个来源都没有，于是 4 张卡永远
「行情待同步」。本文件逐条钉住这些判据：

- 现货缺标记价时取该标的最近一根已收盘 K 线的收盘价（永续不拿收盘价冒充标记价）；
- 库里一个来源都没有时，现货兜底读一次 OKX 公共 ticker，取不到就留空；
- 标记价带来源与报价时刻，页面据此说明价格有多旧；价格时刻早于一个日线周期时
  必须标成「过期 N 天」，不能和实时价并列展示；
- 尘埃只在卡片列表里隐藏，快照行不删；隐藏条数经 `hidden_dust_count` 给出；
- 现货没有止损概念（`stop_supported=False`），不能显示成「未取到」；
- 现货的盈亏与投入直接取落库值（上游 `spotUpl` / `spotUplRatio` / `openAvgPx × spotBal`），
  卡片不重算，也不把「没有成本价」显示成 0。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.core import AccountSnapshot, Bar, ExchangePosition, Timeframe
from app.exchange import OkxClient
from app.exchange.okx.instruments import parse_instruments
from app.instrument import sync_instruments
from app.market import upsert_candles
from app.positions import exchange_positions, position_cards, record_exchange_snapshot
from app.positions import service as positions_service
from tests.api.conftest import latest_opens, seed_daily
from tests.exchange.conftest import SPOT_INSTRUMENT, SWAP_INSTRUMENT

CAPTURED_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
TICKER_AT = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
DAY = timedelta(days=1)
SPOT_INST_ID = "XAAPL-USDT"
SWAP_INST_ID = "AAPL-USDT-SWAP"


@pytest.fixture(autouse=True)
def instruments() -> None:
    """两条标的都写进标的表：现货与永续各自的类别决定不同的取价规则。"""

    sync_instruments(parse_instruments([SPOT_INSTRUMENT, SWAP_INSTRUMENT]))


@pytest.fixture(autouse=True)
def clean_settings_cache():
    """阈值与凭证都从进程配置读；用例改过的环境变量不能漏到下一个用例。"""

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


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


def _spot(
    pos_id: str = "XAAPL-USDT:long",
    *,
    size: str = "0.1478",
    avg_px: str = "0",
    upl: str | None = None,
    upl_ratio: str | None = None,
) -> ExchangePosition:
    return ExchangePosition(
        pos_id=pos_id,
        inst_id=SPOT_INST_ID,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal(avg_px),
        mark_px=None,
        upl=None if upl is None else Decimal(upl),
        upl_ratio=None if upl_ratio is None else Decimal(upl_ratio),
        # 现货没有杠杆、没有强平价、没有保证金：与适配层推导出的行同一形状。
        lever=None,
        mgn_mode=None,
        liq_px=None,
        margin=None,
    )


def _swap(
    pos_id: str = "AAPL-USDT-SWAP:long",
    *,
    size: str = "2",
    mark_px: str | None = "231.42",
    #: 上游 `margin`：逐仓给值，全仓为空（`None`）。
    margin: str | None = "154.28",
) -> ExchangePosition:
    return ExchangePosition(
        pos_id=pos_id,
        inst_id=SWAP_INST_ID,
        pos_side="long",
        size=Decimal(size),
        avg_px=Decimal("226.80"),
        mark_px=None if mark_px is None else Decimal(mark_px),
        upl=Decimal("10"),
        upl_ratio=Decimal("0.02"),
        lever=Decimal("3"),
        mgn_mode="isolated",
        liq_px=None,
        margin=None if margin is None else Decimal(margin),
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


def _patch_ticker(
    monkeypatch: pytest.MonkeyPatch, quotes: dict[str, tuple[str, datetime]]
) -> list[str]:
    """把兜底报价换成录制式应答；返回实际被请求过的 instId（用来证明有没有打上游）。"""

    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        inst_id = request.url.params["instId"]
        asked.append(inst_id)
        if inst_id not in quotes:
            return httpx.Response(200, json={"code": "0", "msg": "", "data": []})
        last, ts = quotes[inst_id]
        return httpx.Response(
            200,
            json={
                "code": "0",
                "msg": "",
                "data": [
                    {
                        "instId": inst_id,
                        "last": last,
                        "open24h": last,
                        "ts": str(round(ts.timestamp() * 1000)),
                    }
                ],
            },
        )

    client = OkxClient(
        settings=Settings(okx_rest_base_url="https://okx.test", okx_http_max_retries=0),
        transport=httpx.MockTransport(handler),
        sleep=lambda _seconds: None,
    )
    monkeypatch.setattr(positions_service, "OkxClient", lambda **_kwargs: client)
    return asked


def test_spot_card_takes_the_mark_price_from_the_latest_candle(client: TestClient) -> None:
    """AC1：现货缺标记价，用库里最近一根日线的收盘价补，最新价格随之算得出来。"""

    seed_daily(SPOT_INST_ID, ["340", "350", "352.99"])
    _write([_spot()])

    card = position_cards().items[0]

    assert card.mark_px == Decimal("352.99")
    assert card.mark_px_source == "okx"


def test_swap_mark_price_is_never_taken_from_a_candle(client: TestClient) -> None:
    """永续的标记价由交易所给；缺了就留空，不拿收盘价冒充强平价口径。"""

    seed_daily(SWAP_INST_ID, ["231.42"])
    _write([_swap(mark_px=None)])

    card = position_cards().items[0]

    assert card.mark_px is None
    # 投入取上游保证金，不随标记价缺失而变。
    assert card.cost == Decimal("154.28")


def test_spot_profit_and_cost_come_from_the_upstream_fields(client: TestClient) -> None:
    """AC1 / AC2：现货的收益与投入直接取落库值，卡片不重算。

    落库值来自上游 `spotUpl` / `spotUplRatio` / `openAvgPx × spotBal`（见
    `tests/exchange/test_private_positions.py`）。这里钉住卡片侧：负收益原样带负号，
    投入 = 成本价 × 数量；上游没给成本价时两者都留空，显示成「未提供」而不是 0。
    """

    seed_daily(SPOT_INST_ID, ["352.99"])

    _write(
        [
            _spot(
                "XAAPL-USDT:long",
                size="2",
                avg_px="300",
                upl="-6.82",
                upl_ratio="-0.0114",
            )
        ]
    )
    priced = position_cards().items[0]
    assert priced.upl == Decimal("-6.82")
    assert priced.upl_ratio == Decimal("-0.0114")
    assert priced.cost == Decimal("600")

    record_exchange_snapshot(
        captured_at=CAPTURED_AT,
        source="okx_rest",
        snapshot=_snapshot(),
        positions=[_spot("XAAPL-USDT:long", size="2", avg_px="0")],
        stops=[],
        stops_available=True,
    )
    unknown = position_cards().items[0]
    assert unknown.mark_px == Decimal("352.99")
    assert unknown.upl is None
    assert unknown.upl_ratio is None
    assert unknown.cost is None


def test_dust_is_hidden_from_the_cards_but_kept_in_the_snapshot(client: TestClient) -> None:
    """AC2：名义价值低于阈值的行不进列表，快照里一行都不删，隐藏条数如实给出。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write(
        [
            _spot("XAAPL-USDT:dust", size="0.000001"),
            _spot("XAAPL-USDT:long", size="0.1478"),
        ]
    )

    view = position_cards()

    assert [card.pos_id for card in view.items] == ["XAAPL-USDT:long"]
    assert view.hidden_dust_count == 1
    # 历史对账还要这些行：快照读侧照旧给出两条。
    assert len(exchange_positions().items) == 2


def test_a_row_without_any_quote_is_not_treated_as_dust(client: TestClient) -> None:
    """算不出名义价值的行照样出卡片：不能拿「没有价格」断言它「不到 1 USDT」。

    兜底报价被 conftest 关掉（单测不联网），因此这里就是「库里没有 K 线、上游也取不到」
    的最坏情形。
    """

    _write([_spot()])

    view = position_cards()

    assert [card.pos_id for card in view.items] == ["XAAPL-USDT:long"]
    # 算不出名义价值就不判尘埃：隐藏条数为 0，卡片照出。
    assert view.hidden_dust_count == 0


def test_the_dust_threshold_comes_from_the_process_settings(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """阈值可配置：把它降到 0.1 USDT 后，名义 0.35 的持仓重新出现在列表里。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write([_spot(size="0.001")])
    assert position_cards().hidden_dust_count == 1

    monkeypatch.setenv("POSITION_DUST_NOTIONAL", "0.1")
    get_settings.cache_clear()

    assert position_cards().hidden_dust_count == 0


def test_spot_cards_have_no_stop_concept(client: TestClient) -> None:
    """AC3：现货不标「未取到」——它根本没有止损；永续照旧按三态给出。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write([_spot(), _swap()])

    cards = {card.pos_id: card for card in position_cards().items}

    assert cards["XAAPL-USDT:long"].stop_supported is False
    assert cards["AAPL-USDT-SWAP:long"].stop_supported is True


def test_spot_and_swap_of_one_product_carry_different_forms(client: TestClient) -> None:
    """AC6：同一产品名的两张卡片靠 `inst_type` 区分形态，不再看起来是同一个标的。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write([_spot(), _swap()])

    cards = {card.inst_id: card for card in position_cards().items}
    spot = cards[SPOT_INST_ID]
    swap = cards[SWAP_INST_ID]

    # 产品名按设计保持产品级：单标的敞口靠它把现货与永续合并（见 `risk/exposure.py`）。
    assert spot.display_symbol == swap.display_symbol == "AAPL-USDT"
    # 形态不同，界面据此标出「现货 / 永续」，两张卡片才能被分辨。
    assert (spot.inst_type, swap.inst_type) == ("SPOT", "SWAP")


def test_cost_is_the_money_invested_not_the_notional(client: TestClient) -> None:
    """AC4：卡片给的是「投入」（现货成本价 × 数量、合约保证金），不是名义价值与占比。"""

    seed_daily(SPOT_INST_ID, ["100"])
    _write(
        [
            _spot("XAAPL-USDT:long", size="1", avg_px="80"),  # 投入 80
            _spot("XAAPL-USDT:dust", size="0.000001"),  # 尘埃，隐藏
            _swap("AAPL-USDT-SWAP:long", size="2"),  # 投入 = 上游保证金 154.28
        ]
    )

    view = position_cards()
    costs = {card.pos_id: card.cost for card in view.items}

    assert costs == {
        "XAAPL-USDT:long": Decimal("80"),
        "AAPL-USDT-SWAP:long": Decimal("154.28"),
    }
    assert view.hidden_dust_count == 1


def test_swap_cost_falls_back_to_notional_over_leverage(client: TestClient) -> None:
    """全仓模式上游不下发 `margin`：投入按「名义价值 ÷ 杠杆」折算，不填 0。

    逐仓才给 `margin`；全仓拿到的是空字符串，直接当 0 会显示成「一分钱没投」。
    """

    _write([_swap(margin=None)])

    card = position_cards().items[0]

    assert card.cost == Decimal("2") * Decimal("231.42") / Decimal("3")


def test_the_api_reports_the_hidden_dust_count(client: TestClient) -> None:
    """AC2 / AC4 契约：接口给出 `hidden_dust_count` 与 `cost`，不再下发名义与占比。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write([_spot("XAAPL-USDT:dust", size="0.000001"), _spot()])

    response = client.get("/api/positions/cards")

    assert response.status_code == 200
    body = response.json()
    assert body["hidden_dust_count"] == 1
    assert body["items"][0]["stop_supported"] is False
    assert "cost" in body["items"][0]
    assert "notional" not in body["items"][0]
    assert "weight_pct" not in body["items"][0]


def test_spot_without_candles_falls_back_to_the_public_ticker(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC1 兜底：库里一行 K 线都没有的现货，用 OKX 公共 ticker 补上标记价。"""

    _write([_spot(size="0.6259")])
    _patch_ticker(monkeypatch, {"XAAPL-USDT": ("26.61", TICKER_AT)})

    card = position_cards().items[0]

    assert card.mark_px == Decimal("26.61")
    assert card.mark_px_source == "okx_ticker"
    assert card.mark_px_at == TICKER_AT
    assert card.cost is None  # 上游没给成本价：投入未知，不填 0


def test_the_fallback_price_makes_dust_detection_work(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC2：兜底价让「没有 K 线的尘埃」也能算出来，不必再以卡片形式占位。"""

    _write(
        [
            _spot("XAAPL-USDT:dust", size="0.000001"),
            _spot("XAAPL-USDT:long", size="0.6259"),
        ]
    )
    _patch_ticker(monkeypatch, {"XAAPL-USDT": ("26.61", TICKER_AT)})

    view = position_cards()

    assert [card.pos_id for card in view.items] == ["XAAPL-USDT:long"]
    assert view.hidden_dust_count == 1


def test_a_candle_price_wins_over_the_fallback_and_carries_its_own_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """有 K 线就不打上游；标记价带上那根 K 线的来源与收盘时刻。"""

    seed_daily(SPOT_INST_ID, ["340", "352.99"])
    _write([_spot()])
    ticker_calls = _patch_ticker(monkeypatch, {"XAAPL-USDT": ("26.61", TICKER_AT)})

    card = position_cards().items[0]

    assert ticker_calls == []
    assert card.mark_px == Decimal("352.99")
    # 来源就是那根 K 线的来源，不是兜底的 `okx_ticker`。
    assert card.mark_px_source == "okx"
    # 收盘时刻 = 开盘时刻 + 一个日线周期。
    assert card.mark_px_at == latest_opens(2)[-1] + DAY


def test_the_fallback_is_skipped_when_upstream_is_unreachable(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """兜底取不到价时卡片留空，不编价格、也不把整页请求拖失败。"""

    from app.exchange import ExchangeError

    def _boom(**_kwargs: object) -> None:
        raise ExchangeError("上游不可用")

    from app.positions import service as positions_service

    monkeypatch.setattr(positions_service, "OkxClient", _boom)
    _write([_spot()])

    view = position_cards()

    assert view.items[0].mark_px is None
    assert view.items[0].mark_px_source is None
    assert view.items[0].cost is None


def test_spot_profit_is_unknown_when_upstream_reports_zero(client: TestClient) -> None:
    """没有成本价时上游 `spotUpl` 记 0（表示没有持仓成本），卡片不能显示成「不亏不赚」。"""

    seed_daily(SPOT_INST_ID, ["352.99"])
    _write([_spot(size="0.1478", avg_px="0", upl="0")])

    card = position_cards().items[0]

    assert card.mark_px == Decimal("352.99")
    assert card.upl is None
    assert card.upl_ratio is None


class _FixedClock:
    """固定时刻的时钟：过期判定用请求时刻，不用真实时间。"""

    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


def _daily(inst_id: str, open_time: datetime, close: str = "352.99") -> None:
    """写一根指定开盘时刻的日线：过期判定完全由 `open_time` 决定。"""

    upsert_candles(
        [
            Bar(
                inst_id=inst_id,
                timeframe=Timeframe.parse("1d"),
                open_time=open_time,
                open=Decimal(close),
                high=Decimal(close),
                low=Decimal(close),
                close=Decimal(close),
                volume=Decimal("10"),
                confirm=True,
                source="okx_spot",
            )
        ]
    )


def test_a_stale_candle_price_is_flagged_as_expired(client: TestClient) -> None:
    """AC3：日线停更 8 天时，卡片把最后一次已知价标成过期，并给出过期天数。

    价格本身不改（改了就成了编数据），但必须能被界面区分出来：`mark_px_stale`
    为真且 `mark_px_age_days` 给出向上取整的天数。
    """

    open_time = NOW - timedelta(days=8)
    _daily(SPOT_INST_ID, open_time)
    _write([_spot()])

    card = position_cards(clock=_FixedClock(NOW)).items[0]

    # 价格是那根 8 天前 K 线的收盘价：它是最后一次已知价，不是当前价。
    assert card.mark_px == Decimal("352.99")
    # 收盘时刻 = 开盘时刻 + 一个日线周期，因此过期 7 天。
    assert card.mark_px_stale is True
    assert card.mark_px_age_days == 7


def test_a_fresh_candle_price_is_not_flagged(client: TestClient) -> None:
    """一个日线周期以内的收盘价仍当当前价用，不误报过期。"""

    _daily(SPOT_INST_ID, NOW - DAY - timedelta(hours=1))
    _write([_spot()])

    card = position_cards(clock=_FixedClock(NOW)).items[0]

    assert card.mark_px == Decimal("352.99")
    assert card.mark_px_stale is False
    assert card.mark_px_age_days is None


def test_an_exchange_mark_price_goes_stale_too(client: TestClient) -> None:
    """过期判定只看价格时刻，不看来源：几天前的持仓快照同样是最后一次已知价。"""

    _write([_swap()])

    card = position_cards(clock=_FixedClock(CAPTURED_AT + timedelta(days=3))).items[0]

    assert card.mark_px_source == "okx_rest"
    assert card.mark_px_stale is True
    assert card.mark_px_age_days == 3
