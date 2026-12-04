import { describe, expect, it } from "vitest";

import type { BacktestChartCandle, BacktestTradeFillRow } from "./api";
import {
  MAX_ZOOM,
  MIN_CANDLE_WIDTH,
  REPLAY_LABEL_WIDTH,
  REPLAY_PAD_RIGHT,
  REPLAY_WIDTH,
  candleWidthOf,
  clampZoom,
  equityGeometry,
  barIndexOf,
  fillRows,
  focusRange,
  isLineMode,
  klineGeometry,
  mergeReplayBars,
  parseRunIds,
  plotWidth,
  replayHref,
  visibleCount,
  visibleRange,
  windowLabel,
  windowRange,
  zoomAll,
  zoomIn,
  zoomOut,
  zoomWheel,
  type ReplayBar,
} from "./backtest-replay";

/** 造一段看得懂的行情：收盘价从 100 起每根 +0.5，开高低收都是同一个价。 */
function bars(count: number, cursorPnlBase = 0): ReplayBar[] {
  return Array.from({ length: count }, (_unused, index) => {
    const price = 100 + index * 0.5;
    const candle: BacktestChartCandle = {
      time: `2026-01-${String((index % 28) + 1).padStart(2, "0")}T00:00:00Z`,
      open: price.toFixed(1),
      high: (price + 1).toFixed(1),
      low: (price - 1).toFixed(1),
      close: price.toFixed(1),
      volume: "10",
      is_complete: true,
      source: "okx_spot",
    };
    return {
      index,
      time: candle.time,
      pnl: (cursorPnlBase + index).toFixed(2),
      candle,
    };
  });
}

/** 接口给的成交腿：一进一出，其余字段是它所属的那笔完整交易。 */
function fills(exitTime = "2026-01-09T00:00:00Z"): BacktestTradeFillRow[] {
  const trade = {
    trade_id: "tr-1",
    product_key: "AAPL",
    inst_id: "XAAPL-USDT",
    inst_type: "SPOT" as const,
    side: "long" as const,
    qty: "8.63",
    entry_time: "2026-01-02T00:00:00Z",
    entry_price: "101",
    exit_time: "2026-01-09T00:00:00Z",
    exit_price: "103",
    fee: "0.87",
    slippage: "0.44",
    funding: null,
    pnl: "17.26",
    net_pnl: "16.39",
    reason: "MA20 下穿 MA60",
  };
  return [
    {
      ...trade,
      kind: "entry",
      time: "2026-01-02T00:00:00Z",
      direction: "buy",
      price: "101",
      amount: "871.63",
    },
    {
      ...trade,
      kind: "exit",
      time: exitTime,
      direction: "sell",
      price: "103",
      amount: "888.89",
    },
  ];
}

/** 图表标记只关心「哪一根、买卖方向」，与成交腿的其余字段无关。 */
function markers(): { index: number; side: "buy" | "sell" }[] {
  return [
    { index: 1, side: "buy" },
    { index: 8, side: "sell" },
  ];
}

describe("缩放窗口", () => {
  it("默认显示全部", () => {
    expect(zoomAll()).toBe(1);
    expect(visibleCount(365, 1)).toBe(365);
    expect(windowRange(365, 1, 364)).toEqual({ start: 0, end: 364, visible: 365 });
  });

  it("「+」「−」按固定倍率缩放，并夹在 1 到 8 之间", () => {
    expect(zoomIn(1)).toBeCloseTo(1.6, 10);
    expect(zoomOut(1.6)).toBeCloseTo(1, 10);
    expect(zoomIn(MAX_ZOOM)).toBe(MAX_ZOOM);
    expect(zoomOut(1)).toBe(1);
    expect(clampZoom(Number.NaN)).toBe(1);
  });

  it("滚轮向上放大、向下缩小", () => {
    expect(zoomWheel(1, -120)).toBeCloseTo(1.25, 10);
    expect(zoomWheel(1.25, 120)).toBeCloseTo(1, 10);
  });

  it("四种缩放方式都改变窗口范围与蜡烛数", () => {
    const before = windowRange(365, 1, 364);
    const viaPlus = zoomIn(1);
    const viaMinus = zoomOut(MAX_ZOOM);
    const viaWheel = zoomWheel(1, -120);
    const viaAll = zoomAll();

    expect(before.visible).toBe(365);
    expect(visibleCount(365, viaPlus)).toBe(228);
    expect(visibleCount(365, viaMinus)).toBe(73);
    expect(visibleCount(365, viaWheel)).toBe(292);
    expect(visibleCount(365, viaAll)).toBe(365);

    const zoomed = windowRange(365, viaPlus, 364);
    expect(zoomed).toEqual({ start: 137, end: 364, visible: 228 });
  });

  it("放大后窗口跟着光标走，光标不会被甩出屏幕", () => {
    const range = windowRange(365, 4, 100);
    expect(range.visible).toBe(91);
    expect(range.start).toBeLessThanOrEqual(100);
    expect(range.end).toBeGreaterThanOrEqual(100);
  });

  it("最少显示 8 根，最多放 8 倍", () => {
    expect(visibleCount(365, MAX_ZOOM)).toBe(46);
    expect(visibleCount(20, 100)).toBe(8);
    expect(windowRange(3, 8, 2)).toEqual({ start: 0, end: 2, visible: 3 });
    expect(windowRange(0, 1, 0)).toEqual({ start: 0, end: 0, visible: 0 });
  });

  it("窗口文案写明第几根到第几根", () => {
    expect(windowLabel({ start: 136, end: 363, visible: 228 }, 365)).toBe(
      "显示第 137–364 根（共 365）",
    );
    expect(windowLabel({ start: 0, end: 0, visible: 0 }, 0)).toBe("没有可回放的 K 线");
  });
});

describe("定位到某一笔", () => {
  it("±60 根居中：370 根里第 201 根定位后可见 121 根", () => {
    expect(focusRange(370, 200)).toEqual({ start: 140, end: 260, visible: 121 });
    expect(visibleRange(370, 1, 369, 200)).toEqual({ start: 140, end: 260, visible: 121 });
  });

  it("边界处收窄，不越界", () => {
    expect(focusRange(370, 0)).toEqual({ start: 0, end: 60, visible: 61 });
    expect(focusRange(370, 369)).toEqual({ start: 309, end: 369, visible: 61 });
    expect(focusRange(370, -5)).toEqual({ start: 0, end: 60, visible: 61 });
    expect(focusRange(0, 10)).toEqual({ start: 0, end: 0, visible: 0 });
  });

  it("没有定位时窗口照旧按缩放与光标算", () => {
    expect(visibleRange(370, 1, 369, null)).toEqual(windowRange(370, 1, 369));
    expect(visibleRange(370, 2, 369, null).visible).toBe(185);
  });

  it("定位时窗口以那一根为中心，几何按新窗口出蜡烛", () => {
    const overview = klineGeometry(bars(370), [], 369, 1);
    const focused = klineGeometry(bars(370), [], 369, 1, 200);

    expect(overview.range.visible).toBe(370);
    expect(focused.range).toEqual({ start: 140, end: 260, visible: 121 });
    expect(focused.candles).toHaveLength(121);
    expect(focused.focusMarker).not.toBeNull();
    expect(focused.focusMarker?.index).toBe(200);
  });

  it("常驻标记不随窗口增减：窗口外也照样算出来，只有光标之后的被挡掉", () => {
    const trades = [
      { index: 3, side: "buy" as const },
      { index: 100, side: "sell" as const },
      { index: 300, side: "buy" as const },
    ];
    const focused = klineGeometry(bars(370), trades, 369, 1, 200);

    // 三笔都在光标之前；窗口只覆盖 140–260，但标记一个都不少。
    expect(focused.markers.map((marker) => marker.index)).toEqual([3, 100, 300]);
    expect(klineGeometry(bars(370), trades, 100, 1, 200).markers).toHaveLength(2);
  });

  it("累计收益区跟着定位窗口换横向比例尺", () => {
    const equity = equityGeometry(bars(370), 369, 1, 200);

    expect(equity.range).toEqual({ start: 140, end: 260, visible: 121 });
    // 光标在窗口右侧之外，仍能算出坐标（渲染时落到图外）。
    expect(equity.cursorX).toBeGreaterThan(0);
  });
});

describe("密度切折线", () => {
  it("365 根时蜡烛窄于 3px，必须折线", () => {
    const range = windowRange(365, 1, 364);
    expect(plotWidth()).toBe(REPLAY_WIDTH - REPLAY_LABEL_WIDTH - REPLAY_PAD_RIGHT);
    expect(candleWidthOf(range)).toBeLessThan(MIN_CANDLE_WIDTH);
    expect(isLineMode(range)).toBe(true);
  });

  it("60 根时蜡烛够宽，保持蜡烛", () => {
    const range = windowRange(60, 1, 59);
    expect(candleWidthOf(range)).toBeGreaterThan(MIN_CANDLE_WIDTH);
    expect(isLineMode(range)).toBe(false);
  });

  it("365 根折线模式下不产生蜡烛体，只产生折线", () => {
    const geometry = klineGeometry(bars(365), [], 364, 1);

    expect(geometry.lineMode).toBe(true);
    expect(geometry.candles).toHaveLength(0);
    expect(geometry.pastLine.length).toBeGreaterThan(0);
    expect(geometry.pastLine.split(" ")).toHaveLength(365);
  });

  it("60 根蜡烛模式下一根一个蜡烛体，宽度与几何一致", () => {
    const geometry = klineGeometry(bars(60), [], 59, 1);

    expect(geometry.lineMode).toBe(false);
    expect(geometry.candles).toHaveLength(60);
    expect(geometry.pastLine).toBe("");
    expect(geometry.candles[0]?.bodyWidth).toBeCloseTo(geometry.candleWidth, 10);
  });
});

describe("光标之后的暗色", () => {
  it("光标之后的 K 线带 future 标记，之前的没有", () => {
    const geometry = klineGeometry(bars(60), [], 30, 1);

    expect(geometry.candles.filter((candle) => candle.future)).toHaveLength(29);
    expect(geometry.candles[30]?.future).toBe(false);
    expect(geometry.candles[31]?.future).toBe(true);
  });

  it("折线模式下也把未来段拆出来，而不是整条一样亮", () => {
    const geometry = klineGeometry(bars(365), [], 200, 1);

    expect(geometry.pastLine.split(" ")).toHaveLength(201);
    expect(geometry.futureLine.split(" ")).toHaveLength(164);
  });

  it("买卖标记只画已发生的", () => {
    const geometry = klineGeometry(bars(60), markers(), 4, 1);

    expect(geometry.markers.map((marker) => marker.direction)).toEqual(["buy"]);
    const later = klineGeometry(bars(60), markers(), 8, 1);
    expect(later.markers.map((marker) => marker.direction)).toEqual(["buy", "sell"]);
  });

  it("累计收益曲线同样在光标处分开，并给出光标点", () => {
    const geometry = equityGeometry(bars(60), 30, 1);

    expect(geometry.hasValues).toBe(true);
    expect(geometry.pastLine.split(" ")).toHaveLength(31);
    expect(geometry.futureLine.split(" ")).toHaveLength(30);
    expect(geometry.cursorY).not.toBeNull();
    expect(geometry.lowLabel).toBe("0");
    expect(geometry.highLabel).toBe("59");
  });

  it("没有行情时几何仍返回窗口，但不画蜡烛与刻度", () => {
    const empty = bars(3).map((bar) => ({ ...bar, candle: null }));

    const geometry = klineGeometry(empty, [], 2, 1);
    expect(geometry.hasCandles).toBe(false);
    expect(geometry.candles).toHaveLength(0);
    expect(geometry.priceTicks).toHaveLength(0);
    expect(equityGeometry(empty, 2, 1).hasValues).toBe(true);
  });
});

describe("买卖表行", () => {
  it("一腿一行：时间、方向、价格、数量与金额来自这一腿，盈亏与手续费只在平仓行给数", () => {
    const rows = fillRows(bars(20), fills(), 30);

    expect(rows.map((row) => [row.sideLabel, row.pnl, row.fee, row.amount])).toEqual([
      ["买入", null, null, "871.63"],
      ["卖出", "17.26", "0.87", "888.89"],
    ]);
    expect(rows.map((row) => row.time)).toEqual(["2026-01-02 00:00", "2026-01-09 00:00"]);
    expect(rows.map((row) => row.index)).toEqual([1, 8]);
  });

  it("光标之后的成交整行标成 future", () => {
    const rows = fillRows(bars(20), fills(), 4);

    expect(rows.map((row) => row.future)).toEqual([false, true]);
  });

  it("日线开盘时刻对不上时，取不晚于它的最近一根，而不是点了没反应", () => {
    // 2026-01-09 的日线是 16:00 UTC 开盘；成交记在当天 00:00，精确匹配必然落空。
    const daily = bars(20).map((bar) => ({
      ...bar,
      time: bar.time.replace("T00:00:00Z", "T16:00:00Z"),
    }));
    const rows = fillRows(daily, fills("2026-01-09T00:00:00Z"), 4);

    // 取 1 月 8 日那一根：最后一根不晚于 00:00 的日线。
    expect(rows.map((row) => row.index)).toEqual([0, 7]);
    expect(rows.map((row) => row.future)).toEqual([false, true]);
  });

  it("成交时刻晚于时间轴取最后一根，早于第一根取第一根；时间轴空才是 -1", () => {
    expect(fillRows(bars(20), fills("2026-02-01T00:00:00Z"), 30).map((row) => row.index)).toEqual([
      1, 19,
    ]);
    expect(barIndexOf(bars(20), "2025-12-01T00:00:00Z")).toBe(0);
    expect(barIndexOf(bars(20), "2026-01-05T00:00:00Z")).toBe(4);
    expect(barIndexOf([], "2026-01-05T00:00:00Z")).toBe(-1);
  });
});

describe("回放页的取数与地址", () => {
  it("运行标识从查询参数里拆开、去重、丢空项并保持顺序", () => {
    expect(parseRunIds("bt_1, bt_2 ,,bt_1")).toEqual(["bt_1", "bt_2"]);
    expect(parseRunIds("")).toEqual([]);
    expect(parseRunIds(null)).toEqual([]);
  });

  it("地址按顺序拼上全部运行标识", () => {
    expect(replayHref(["bt_1", "bt 2"])).toBe("/backtests/replay?runs=bt_1,bt%202");
    expect(replayHref([])).toBe("/backtests/replay?runs=");
  });

  it("回放点与 K 线按时刻对齐，缺行情的那根留成 null", () => {
    const candles = bars(3);
    const merged = mergeReplayBars(
      [candles[0]!.candle!, candles[2]!.candle!],
      [
        { index: 0, time: candles[0]!.time, cumulative_pnl: "0" },
        { index: 1, time: candles[1]!.time, cumulative_pnl: "12" },
        { index: 2, time: candles[2]!.time, cumulative_pnl: "31" },
      ],
    );

    expect(merged.map((bar) => bar.candle === null)).toEqual([false, true, false]);
    expect(merged.map((bar) => bar.pnl)).toEqual(["0", "12", "31"]);
  });
});
