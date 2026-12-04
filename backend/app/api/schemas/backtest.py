"""回测契约：请求配置、运行结果、排名、参数扫描。

数据源（`data_source`）是一等参数：代理数据与 OKX 实盘标的分开存放与排序，
列表/排名接口必须显式带数据源，禁止跨源聚合（见 decisions.md D3）。
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.api.schemas.common import (
    Bar,
    DataSource,
    DecimalString,
    ExecutionModel,
    InstType,
    ParamValue,
    PositionSide,
    UtcDatetime,
)

__all__ = [
    "BacktestBatchResponse",
    "BacktestChartCandle",
    "BacktestChartResponse",
    "BacktestCosts",
    "BacktestDetailResponse",
    "BacktestEquityPoint",
    "BacktestEquityResponse",
    "BacktestLeg",
    "BacktestMarker",
    "BacktestMetrics",
    "BacktestOverlay",
    "BacktestOverlayPoint",
    "BacktestPortfolio",
    "BacktestRankingResponse",
    "BacktestRankingRow",
    "BacktestReplayPoint",
    "BacktestReplayResponse",
    "BacktestReplayTrade",
    "BacktestRequest",
    "BacktestRunListResponse",
    "BacktestRunSummary",
    "BacktestSweepCombo",
    "BacktestSweepRequest",
    "BacktestSweepResponse",
    "BacktestTargets",
    "BacktestTrade",
    "BacktestTradeFill",
    "BacktestTradeListResponse",
    "CandleBackfillInstrument",
    "CandleBackfillJobItem",
    "CandleBackfillPlan",
    "CandleBackfillProgress",
    "CandleBackfillRequest",
    "CandleBackfillResponse",
    "CandleBackfillWindow",
    "EquityPoint",
    "GroupEquityPoint",
    "RankingMetric",
    "RunStatus",
    "TimeSplit",
]

RunStatus = Literal["queued", "running", "succeeded", "failed"]
RankingMetric = Literal["total_return_pct", "max_drawdown_pct", "sharpe", "profit_factor"]


class BacktestTargets(BaseModel):
    """标的范围：单标的 / 手选多个 / 自选分组 / Watchlist 全部 / 全市场。"""

    mode: Literal["single", "list", "watchlist", "group", "all"]
    inst_ids: list[str] = Field(default_factory=list)
    group: str | None = None


class BacktestCosts(BaseModel):
    maker_fee_bps: DecimalString
    taker_fee_bps: DecimalString
    slippage_bps: DecimalString
    spread_bps: DecimalString


class BacktestRequest(BaseModel):
    """一次回测的全部可复现输入。结果必须能按这份配置重放。"""

    strategy_version_id: str
    targets: BacktestTargets
    bar: Bar
    start_date: date
    end_date: date
    initial_capital: DecimalString
    quote_currency: str
    position_size: DecimalString
    max_position_pct: DecimalString
    costs: BacktestCosts
    # 永续资金费默认开启；关闭需显式传 false，且随结果落库（decisions.md D2）。
    funding_enabled: bool = True
    execution_model: ExecutionModel
    data_source: DataSource


class BacktestMetrics(BaseModel):
    initial_capital: DecimalString
    final_capital: DecimalString
    total_return_pct: DecimalString
    annualized_return_pct: DecimalString | None = None
    max_drawdown_pct: DecimalString
    win_rate: DecimalString
    payoff_ratio: DecimalString
    profit_factor: DecimalString
    sharpe: DecimalString
    trade_count: int
    avg_holding_hours: DecimalString
    max_single_win: DecimalString
    max_single_loss: DecimalString
    # 仅永续：缺失与真 0 必须可区分，覆盖率不足时前端显式标注。
    funding_total: DecimalString | None = None
    funding_coverage_pct: DecimalString | None = None
    funding_missing_count: int | None = None


_EXAMPLE_METRICS = {
    "initial_capital": "10000",
    "final_capital": "11240.55",
    "total_return_pct": "12.4055",
    "annualized_return_pct": "48.21",
    "max_drawdown_pct": "-6.12",
    "win_rate": "0.54",
    "payoff_ratio": "1.72",
    "profit_factor": "1.95",
    "sharpe": "1.31",
    "trade_count": 37,
    "avg_holding_hours": "18.4",
    "max_single_win": "312.40",
    "max_single_loss": "-158.20",
    "funding_total": "-12.84",
    "funding_coverage_pct": "100",
    "funding_missing_count": 0,
}

_EXAMPLE_RUN = {
    "run_id": "bt_0001",
    "status": "succeeded",
    "strategy_version_id": "sv_0001",
    "params": {"reversion_window": 3, "strength_window": 2, "pair_count": 1},
    "data_source": "okx",
    "inst_id": "XAAPL-USDT",
    "inst_type": "SPOT",
    "bar": "1h",
    "start_date": "2026-08-01",
    "end_date": "2026-11-01",
    "symbol_count": 1,
    "created_at": "2026-11-10T01:20:00Z",
    "finished_at": "2026-11-10T01:21:30Z",
    "metrics": _EXAMPLE_METRICS,
    "error_message": None,
}

_EXAMPLE_REQUEST = {
    "strategy_version_id": "sv_0001",
    "targets": {"mode": "single", "inst_ids": ["XAAPL-USDT"], "group": None},
    "bar": "1h",
    "start_date": "2026-08-01",
    "end_date": "2026-11-01",
    "initial_capital": "10000",
    "quote_currency": "USDT",
    "position_size": "2000",
    "max_position_pct": "0.25",
    "costs": {
        "maker_fee_bps": "2",
        "taker_fee_bps": "5",
        "slippage_bps": "3",
        "spread_bps": "2",
    },
    "funding_enabled": True,
    "execution_model": "next_open",
    "data_source": "okx",
}


class BacktestRunSummary(BaseModel):
    run_id: str
    status: RunStatus
    # 旧运行没有 `strategy_linked_backtests` 关联时为 null；新运行总是有值。
    strategy_version_id: str | None
    # 这次运行实际使用的策略参数：换参数重跑会得到新的一条，列表靠它区分不同组合。
    params: dict[str, ParamValue]
    data_source: DataSource
    # 一次回测只跑一个标的：批量回测按标的分成多条运行，列表与排行榜才有一行可比。
    inst_id: str
    inst_type: InstType
    bar: Bar
    start_date: date
    end_date: date
    symbol_count: int
    created_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    metrics: BacktestMetrics | None = None
    error_message: str | None = None
    #: agent 回测里没有可用决策的根数；条件规则回测为 null（这一版不适用）。
    agent_missing_bars: int | None = None

    model_config = ConfigDict(json_schema_extra={"examples": [_EXAMPLE_RUN]})


class BacktestRunListResponse(BaseModel):
    data_source: DataSource
    items: list[BacktestRunSummary]
    total: int

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [{"data_source": "okx", "items": [_EXAMPLE_RUN], "total": 1}]
        }
    )


class BacktestTrade(BaseModel):
    trade_id: str
    # `product_key` 是同一产品两种形态的配对键，界面按它把现货与永续放在一起看。
    product_key: str
    inst_id: str
    inst_type: InstType
    # 方向是持仓方向（多/空），不是单笔委托的买卖方向：一笔完整交易说的是「这条腿
    # 在多头上赚了多少」，不是「下了买单还是卖单」。
    side: PositionSide
    qty: DecimalString
    entry_time: UtcDatetime
    entry_price: DecimalString
    exit_time: UtcDatetime
    exit_price: DecimalString
    fee: DecimalString
    slippage: DecimalString
    # 资金费按组合记账（`BacktestMetrics.funding_total`），逐腿拆分由 T4.7 承接；
    # 在那之前这里一律为 null，不用 `0` 假装「这条腿没有资金费」。
    funding: DecimalString | None = None
    pnl: DecimalString
    #: 净盈亏 = 价格盈亏 − 手续费；资金费按组合记账，逐腿拆分前为 null。
    net_pnl: DecimalString
    reason: str


class BacktestTradeFill(BacktestTrade):
    """买卖记录的一行：默认是一条成交腿，`view=trade` 时是一笔完整交易。

    `kind` / `time` / `direction` / `price` / `amount` 描述这一腿（开仓或平仓）；其余
    字段来自它所属的整笔交易——盈亏与手续费本来就是整笔交易的账，表格只在平仓行显示，
    因此不在两腿之间拆分。`view=trade` 时这几个腿字段为 null，其余字段与改动前逐字
    一致：交易明细页与 CSV 导出读的还是同一组字段。
    """

    #: 腿名；`view=trade`（一笔交易一行）时为 null。
    kind: Literal["entry", "exit"] | None = None
    #: 这一腿的成交时刻。
    time: UtcDatetime | None = None
    #: 这一腿的买卖方向：多头开仓买入、平仓卖出，空头相反。
    direction: Literal["buy", "sell"] | None = None
    #: 这一腿的成交价。
    price: DecimalString | None = None
    #: 这一腿的成交金额（成交价 × 数量）。
    amount: DecimalString | None = None


class EquityPoint(BaseModel):
    time: UtcDatetime
    equity: DecimalString


class BacktestChartCandle(BaseModel):
    """回测 K 线：只包含本次运行实际用到的 bar，来源与是否收盘原样保留。"""

    time: UtcDatetime
    open: DecimalString
    high: DecimalString
    low: DecimalString
    close: DecimalString
    volume: DecimalString
    is_complete: bool
    source: DataSource


class BacktestMarker(BaseModel):
    """一笔完整交易的入场或出场标记；每个标记都来自 `backtest_trades` 的一行。"""

    trade_id: str
    kind: Literal["entry", "exit"]
    time: UtcDatetime
    price: DecimalString
    side: Literal["buy", "sell"]
    qty: DecimalString
    pnl: DecimalString | None = None
    reason: str | None = None


class BacktestOverlayPoint(BaseModel):
    time: UtcDatetime
    value: DecimalString


class BacktestOverlay(BaseModel):
    name: str
    points: list[BacktestOverlayPoint]


class BacktestChartResponse(BaseModel):
    """K 线图：K 线、来自成交表的买卖标记、由已保存行情算出的均线叠加。"""

    run_id: str
    inst_id: str
    bar: Bar
    data_source: DataSource
    candles: list[BacktestChartCandle]
    markers: list[BacktestMarker]
    overlays: list[BacktestOverlay]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "run_id": "bt_0001",
                    "inst_id": "XAAPL-USDT",
                    "bar": "1d",
                    "data_source": "okx",
                    "candles": [
                        {
                            "time": "2026-11-05T00:00:00Z",
                            "open": "100",
                            "high": "104",
                            "low": "99",
                            "close": "103",
                            "volume": "1200",
                            "is_complete": True,
                            "source": "okx",
                        }
                    ],
                    "markers": [
                        {
                            "trade_id": "tr_0001",
                            "kind": "entry",
                            "time": "2026-11-06T00:00:00Z",
                            "price": "101",
                            "side": "buy",
                            "qty": "8.63",
                            "pnl": None,
                            "reason": None,
                        },
                        {
                            "trade_id": "tr_0001",
                            "kind": "exit",
                            "time": "2026-11-08T00:00:00Z",
                            "price": "103",
                            "side": "sell",
                            "qty": "8.63",
                            "pnl": "17.26",
                            "reason": "MA20 下穿 MA60",
                        },
                    ],
                    "overlays": [
                        {
                            "name": "MA20",
                            "points": [{"time": "2026-11-05T00:00:00Z", "value": "98.40"}],
                        }
                    ],
                }
            ]
        }
    )


class BacktestEquityPoint(BaseModel):
    """净值曲线的一个点；`benchmark_equity` 缺失时保持 null，不补假线。"""

    time: UtcDatetime
    equity: DecimalString
    benchmark_equity: DecimalString | None = None
    #: 相对前高的回撤比率，0 表示新高、-0.05 表示回撤 5%。
    drawdown: DecimalString


class BacktestEquityResponse(BaseModel):
    run_id: str
    #: 基准标识。当前引擎不保存基准行情，缺失时为 null。
    benchmark: str | None = None
    points: list[BacktestEquityPoint]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "run_id": "bt_0001",
                    "benchmark": None,
                    "points": [
                        {
                            "time": "2026-11-05T00:00:00Z",
                            "equity": "10000",
                            "benchmark_equity": None,
                            "drawdown": "0",
                        },
                        {
                            "time": "2026-11-06T00:00:00Z",
                            "equity": "9940",
                            "benchmark_equity": None,
                            "drawdown": "-0.006",
                        },
                    ],
                }
            ]
        }
    )


class BacktestReplayTrade(BaseModel):
    """回放时间轴上的成交事件；`index` 与该运行第几根 K 线对应。"""

    index: int
    trade_id: str
    kind: Literal["entry", "exit"]
    side: Literal["buy", "sell"]
    price: DecimalString
    qty: DecimalString
    #: 这一笔成交的金额（价格 × 数量）。买卖表直接显示，前端不做乘法。
    amount: DecimalString


class BacktestReplayPoint(BaseModel):
    """按 K 线索引排列的一个回放点；全部字段来自已保存的行情与结果。"""

    index: int
    time: UtcDatetime
    close: DecimalString | None = None
    equity: DecimalString
    cash: DecimalString
    position: DecimalString
    #: 该 bar 收盘时的累计收益（净值 − 初始资金）。回放页下方那条曲线直接画它。
    cumulative_pnl: DecimalString
    signal: Literal["BUY", "SELL", "HOLD"]
    indicators: dict[str, DecimalString | None]


class BacktestReplayResponse(BaseModel):
    run_id: str
    bar: Bar
    points: list[BacktestReplayPoint]
    trades: list[BacktestReplayTrade]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "run_id": "bt_0001",
                    "bar": "1d",
                    "points": [
                        {
                            "index": 0,
                            "time": "2026-11-05T00:00:00Z",
                            "close": "103",
                            "equity": "10000",
                            "cash": "10000",
                            "position": "0",
                            "cumulative_pnl": "0",
                            "signal": "HOLD",
                            "indicators": {"ma20": "98.40", "ma60": None},
                        },
                        {
                            "index": 1,
                            "time": "2026-11-06T00:00:00Z",
                            "close": "101",
                            "equity": "10020",
                            "cash": "9128.37",
                            "position": "891.63",
                            "cumulative_pnl": "20",
                            "signal": "BUY",
                            "indicators": {"ma20": "99.10", "ma60": "96.80"},
                        },
                    ],
                    "trades": [
                        {
                            "index": 1,
                            "trade_id": "tr_0001",
                            "kind": "entry",
                            "side": "buy",
                            "price": "101",
                            "qty": "8.63",
                            "amount": "871.63",
                        }
                    ],
                }
            ]
        }
    )


class BacktestTradeListResponse(BaseModel):
    """交易明细分页：`view=fill` 一腿一行（买卖记录表），`view=trade` 一笔交易一行。

    默认视图把每笔完整交易拆成开仓与平仓两条腿，按成交时刻排序，`total` 是腿数；需要
    一笔交易一行时传 `view=trade`，除腿字段为空外，字段与改动前逐字一致。
    """

    run_id: str
    view: Literal["fill", "trade"] = "fill"
    items: list[BacktestTradeFill]
    total: int
    limit: int
    offset: int

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "run_id": "bt_0001",
                    "view": "fill",
                    "items": [
                        {
                            "trade_id": "tr_0001",
                            "kind": "exit",
                            "time": "2026-11-08T00:00:00Z",
                            "direction": "sell",
                            "price": "103",
                            "amount": "888.89",
                            "product_key": "XAAPL",
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "side": "long",
                            "qty": "8.63",
                            "entry_time": "2026-11-06T00:00:00Z",
                            "entry_price": "101",
                            "exit_time": "2026-11-08T00:00:00Z",
                            "exit_price": "103",
                            "fee": "0.87",
                            "slippage": "0.44",
                            "funding": None,
                            "pnl": "17.26",
                            "net_pnl": "16.39",
                            "reason": "MA20 下穿 MA60",
                        }
                    ],
                    "total": 1,
                    "limit": 100,
                    "offset": 0,
                }
            ]
        }
    )


class GroupEquityPoint(BaseModel):
    """等权组合净值：各成员以首点归一化后取平均，`nav` 从 1 开始。"""

    time: UtcDatetime
    nav: DecimalString


class BacktestBatchResponse(BacktestRunSummary):
    """批量回测的创建结果：第一条运行的汇总 + 全部运行标识 + 等权组合净值。"""

    run_ids: list[str]
    combination: Literal["equal_weight"] = "equal_weight"
    combination_note: str = "各成员运行按首点归一化后的净值等权平均；缺失时沿用上一有效点"
    group_equity: list[GroupEquityPoint]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    **_EXAMPLE_RUN,
                    "run_ids": ["bt_0001", "bt_0002"],
                    "combination": "equal_weight",
                    "combination_note": (
                        "各成员运行按首点归一化后的净值等权平均；缺失时沿用上一有效点"
                    ),
                    "group_equity": [
                        {"time": "2026-11-05T00:00:00Z", "nav": "1"},
                        {"time": "2026-11-06T00:00:00Z", "nav": "1.004"},
                    ],
                }
            ]
        }
    )


class BacktestPortfolio(BaseModel):
    """组合级汇总：净敞口、每腿胜率、多腿与空腿的合计盈亏。

    逐腿明细在 `BacktestDetailResponse.legs`：这里只回答「整个组合怎么样」，
    单条腿各自赚了多少放在下面那张表里。
    """

    net_exposure: DecimalString
    leg_win_rate: dict[str, DecimalString]
    long_pnl: DecimalString
    short_pnl: DecimalString


class BacktestLeg(BaseModel):
    """一条腿在本次回测里的汇总：方向、第一笔开仓到最后一笔平仓、成本与贡献。

    `contribution_pct` 是这条腿的**已实现**盈亏占初始资金的百分比。回测结束时仍未
    平掉的仓位只体现在资金曲线里，不在逐腿明细里，因此全部腿的贡献相加可能小于总收益率
    ——差的正是未平仓部分的浮动盈亏。
    """

    product_key: str
    inst_id: str
    inst_type: InstType
    side: PositionSide
    trade_count: int
    entry_time: UtcDatetime
    exit_time: UtcDatetime
    fee: DecimalString
    funding: DecimalString | None = None
    pnl: DecimalString
    contribution_pct: DecimalString


class BacktestDetailResponse(BaseModel):
    """一次回测的完整结果：组合级汇总在上，逐腿明细在下。

    `trades` 是逐笔成交（每笔完整交易的开平仓时刻、价格、成本与盈亏），`legs` 是按
    `product_key` 与方向汇总后的逐腿明细，`equity_curve` 是逐 bar 的资金曲线。
    """

    run: BacktestRunSummary
    request: BacktestRequest
    portfolio: BacktestPortfolio
    legs: list[BacktestLeg]
    trades: list[BacktestTrade]
    equity_curve: list[EquityPoint]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "run": _EXAMPLE_RUN,
                    "request": _EXAMPLE_REQUEST,
                    "portfolio": {
                        "net_exposure": "0.5",
                        "leg_win_rate": {"XAAPL": "0.54"},
                        "long_pnl": "210.45",
                        "short_pnl": "-18.20",
                    },
                    "legs": [
                        {
                            "product_key": "XAAPL",
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "side": "long",
                            "trade_count": 37,
                            "entry_time": "2026-08-04T14:00:00Z",
                            "exit_time": "2026-10-28T06:00:00Z",
                            "fee": "18.40",
                            "funding": None,
                            "pnl": "240.55",
                            "contribution_pct": "2.4055",
                        }
                    ],
                    "trades": [
                        {
                            "trade_id": "tr_0001",
                            "product_key": "XAAPL",
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "side": "long",
                            "qty": "8.63",
                            "entry_time": "2026-08-04T14:00:00Z",
                            "entry_price": "228.10",
                            "exit_time": "2026-08-05T06:00:00Z",
                            "exit_price": "232.44",
                            "fee": "1.98",
                            "slippage": "0.42",
                            "funding": None,
                            "pnl": "35.24",
                            "net_pnl": "33.26",
                            "reason": "MA20 下穿 MA60",
                        }
                    ],
                    "equity_curve": [
                        {"time": "2026-08-01T00:00:00Z", "equity": "10000"},
                        {"time": "2026-11-01T00:00:00Z", "equity": "11240.55"},
                    ],
                }
            ]
        }
    )


class BacktestRankingRow(BaseModel):
    # 同一标的不同参数组合会各占一行，`run_id` 是回到具体运行的身份。
    run_id: str
    inst_id: str
    inst_type: InstType
    params: dict[str, ParamValue]
    total_return_pct: DecimalString
    max_drawdown_pct: DecimalString
    sharpe: DecimalString
    profit_factor: DecimalString
    trade_count: int


class BacktestRankingResponse(BaseModel):
    data_source: DataSource
    metric: RankingMetric
    items: list[BacktestRankingRow]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "data_source": "okx",
                    "metric": "total_return_pct",
                    "items": [
                        {
                            "run_id": "bt_0001",
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "params": {
                                "reversion_window": 3,
                                "strength_window": 2,
                                "pair_count": 1,
                            },
                            "total_return_pct": "12.4055",
                            "max_drawdown_pct": "-6.12",
                            "sharpe": "1.31",
                            "profit_factor": "1.95",
                            "trade_count": 37,
                        }
                    ],
                }
            ]
        }
    )


class TimeSplit(BaseModel):
    name: Literal["train", "validation", "test"]
    start_date: date
    end_date: date


class BacktestSweepRequest(BaseModel):
    """参数组合扫描：网格 + 训练/验证/样本外切分，防止把最优历史参数当结论。"""

    request: BacktestRequest
    param_grid: dict[str, list[ParamValue]]
    splits: list[TimeSplit]


class BacktestSweepCombo(BaseModel):
    params: dict[str, ParamValue]
    metrics: BacktestMetrics | None = None
    error_message: str | None = None


class BacktestSweepResponse(BaseModel):
    sweep_id: str
    status: RunStatus
    data_source: DataSource
    created_at: UtcDatetime
    combos: list[BacktestSweepCombo]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "sweep_id": "sw_0001",
                    "status": "succeeded",
                    "data_source": "okx",
                    "created_at": "2026-11-10T01:30:00Z",
                    "combos": [
                        {
                            "params": {"fast": 10, "slow": 40},
                            "metrics": None,
                            "error_message": None,
                        }
                    ],
                }
            ]
        }
    )


class CandleBackfillRequest(BaseModel):
    """按「标的 + 时间范围 + 周期」补齐 K 线。

    `data_source` 用 `okx` 表示「按标的类别落到 `okx_spot` / `okx_swap`」；写死一个
    类别却给了另一类标的会判错——现货与永续的 K 线分开存放，混写会得到一份没有读取
    方认得的行情。
    """

    instrument_ids: list[str] = Field(min_length=1)
    bar: Bar
    start_date: date
    end_date: date
    data_source: DataSource


class CandleBackfillWindow(BaseModel):
    """一段缺口：`[start, end)` 内应到的 K 线一根都没有。"""

    start: UtcDatetime
    end: UtcDatetime


class CandleBackfillInstrument(BaseModel):
    """一个标的的缺口与回填成本。

    `requests` 按每页 100 根折算，是最乐观的上游往返次数；`missing` 给的是具体缺口
    时段，不是「有没有数据」的布尔值。
    """

    inst_id: str
    inst_type: InstType
    data_source: DataSource
    expected_bars: int
    cached_bars: int
    bars_needed: int
    requests: int
    missing: list[CandleBackfillWindow]
    earliest_available: UtcDatetime | None = None
    latest_available: UtcDatetime | None = None


class CandleBackfillPlan(BaseModel):
    """一次回填的成本清单：已缓存多少、要补多少、要打几次上游。"""

    bar: Bar
    data_source: DataSource
    start_date: date
    end_date: date
    total_bars: int
    total_requests: int
    items: list[CandleBackfillInstrument]

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "bar": "1d",
                    "data_source": "okx_spot",
                    "start_date": "2025-11-29",
                    "end_date": "2026-11-28",
                    "total_bars": 365,
                    "total_requests": 3,
                    "items": [
                        {
                            "inst_id": "XAAPL-USDT",
                            "inst_type": "SPOT",
                            "data_source": "okx_spot",
                            "expected_bars": 365,
                            "cached_bars": 120,
                            "bars_needed": 245,
                            "requests": 3,
                            "missing": [
                                {
                                    "start": "2026-04-01T16:00:00Z",
                                    "end": "2026-11-29T00:00:00Z",
                                }
                            ],
                            "earliest_available": "2025-11-29T16:00:00Z",
                            "latest_available": "2026-03-31T16:00:00Z",
                        }
                    ],
                }
            ]
        }
    )


class CandleBackfillJobItem(BaseModel):
    inst_id: str
    status: RunStatus
    bars_needed: int
    requests: int


class CandleBackfillProgress(BaseModel):
    """回填任务的进度；`done_requests` 是真正取回的页数，`total_requests` 是估计值。"""

    job_id: str
    status: RunStatus
    bar: Bar
    data_source: DataSource
    start_date: date
    end_date: date
    total_bars: int
    total_requests: int
    done_requests: int
    items: list[CandleBackfillJobItem]
    error: str | None = None
    created_at: UtcDatetime
    finished_at: UtcDatetime | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "job_id": "cb_0001",
                    "status": "running",
                    "bar": "1d",
                    "data_source": "okx_spot",
                    "start_date": "2025-11-29",
                    "end_date": "2026-11-28",
                    "total_bars": 365,
                    "total_requests": 4,
                    "done_requests": 2,
                    "items": [
                        {
                            "inst_id": "XAAPL-USDT",
                            "status": "running",
                            "bars_needed": 365,
                            "requests": 4,
                        }
                    ],
                    "error": None,
                    "created_at": "2026-11-29T07:20:00Z",
                    "finished_at": None,
                }
            ]
        }
    )


class CandleBackfillResponse(BaseModel):
    """回填受理结果：没有缺口时 `job` 为 null，`status` 为 `nothing_to_do`。"""

    status: Literal["nothing_to_do", "queued", "running", "succeeded", "failed"]
    plan: CandleBackfillPlan
    job: CandleBackfillProgress | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "status": "queued",
                    "plan": {
                        "bar": "1d",
                        "data_source": "okx_spot",
                        "start_date": "2025-11-29",
                        "end_date": "2026-11-28",
                        "total_bars": 365,
                        "total_requests": 4,
                        "items": [
                            {
                                "inst_id": "XAAPL-USDT",
                                "inst_type": "SPOT",
                                "data_source": "okx_spot",
                                "expected_bars": 365,
                                "cached_bars": 0,
                                "bars_needed": 365,
                                "requests": 4,
                                "missing": [
                                    {
                                        "start": "2025-11-29T16:00:00Z",
                                        "end": "2026-11-29T16:00:00Z",
                                    }
                                ],
                                "earliest_available": None,
                                "latest_available": None,
                            }
                        ],
                    },
                    "job": {
                        "job_id": "cb_0001",
                        "status": "queued",
                        "bar": "1d",
                        "data_source": "okx_spot",
                        "start_date": "2025-11-29",
                        "end_date": "2026-11-28",
                        "total_bars": 365,
                        "total_requests": 4,
                        "done_requests": 0,
                        "items": [
                            {
                                "inst_id": "XAAPL-USDT",
                                "status": "queued",
                                "bars_needed": 365,
                                "requests": 4,
                            }
                        ],
                        "error": None,
                        "created_at": "2026-11-29T07:20:00Z",
                        "finished_at": None,
                    },
                }
            ]
        }
    )
