import { describe, expect, it } from "vitest";

import type { IndicatorDefinition, IndicatorSeries } from "./api";
import {
  CHART_INDICATOR_NAMES,
  indicatorRows,
  indicatorTitle,
  requestParams,
  resolveIndicatorParams,
  seriesByName,
} from "./chart-panes";

/** 与 `GET /api/indicators` 同形状的声明：两个副图 + 布林带 + 一个不画在图上的指标。 */
const MACD: IndicatorDefinition = {
  name: "macd",
  title: "指数平滑异同移动平均",
  summary: "快慢指数均线之差。",
  outputs: ["macd", "signal", "hist"],
  min_bars: 34,
  params: [
    { name: "fast", title: "快线周期", kind: "int", default: 12 },
    { name: "slow", title: "慢线周期", kind: "int", default: 26 },
    { name: "signal", title: "信号线周期", kind: "int", default: 9 },
  ],
};

const RSI: IndicatorDefinition = {
  name: "rsi",
  title: "相对强弱指标",
  summary: "涨跌幅的 Wilder 平滑。",
  outputs: ["rsi"],
  min_bars: 15,
  params: [{ name: "period", title: "周期", kind: "int", default: 14 }],
};

const BOLLINGER: IndicatorDefinition = {
  name: "bollinger",
  title: "布林带",
  summary: "移动平均中轨，上下轨为中轨加减 N 倍标准差。",
  outputs: ["upper", "middle", "lower"],
  min_bars: 20,
  params: [
    { name: "period", title: "周期", kind: "int", default: 20 },
    { name: "num_std", title: "标准差倍数", kind: "float", default: 2 },
  ],
};

const SMA: IndicatorDefinition = {
  name: "sma",
  title: "简单移动平均",
  summary: "算术平均。",
  outputs: ["sma"],
  min_bars: 20,
  params: [{ name: "period", title: "周期", kind: "int", default: 20 }],
};

const CATALOG = [MACD, RSI, BOLLINGER, SMA];

function seriesFor(name: string, points: IndicatorSeries["points"]): IndicatorSeries {
  return { name, params: {}, points };
}

describe("resolveIndicatorParams", () => {
  it("没有存过参数时全部取目录里的默认值", () => {
    const params = resolveIndicatorParams(CATALOG, undefined);

    expect(params).toEqual({
      macd: { fast: 12, slow: 26, signal: 9 },
      rsi: { period: 14 },
      bollinger: { period: 20, num_std: 2 },
    });
  });

  it("存过的参数覆盖默认值，只覆盖提交的那个指标", () => {
    const params = resolveIndicatorParams(CATALOG, { macd: { fast: 6, slow: 13, signal: 5 } });

    expect(params.macd).toEqual({ fast: 6, slow: 13, signal: 5 });
    expect(params.rsi).toEqual({ period: 14 });
  });

  it("只收图表用到的指标，目录里不画的指标不进参数表", () => {
    const params = resolveIndicatorParams(CATALOG, { sma: { period: 60 } });

    expect(CHART_INDICATOR_NAMES).toEqual(["macd", "rsi", "bollinger"]);
    expect(Object.keys(params).sort()).toEqual(["bollinger", "macd", "rsi"]);
  });

  it("存过的未知参数名不发给接口，否则整张图都会 422", () => {
    const params = resolveIndicatorParams(CATALOG, { rsi: { period: 21, nope: 3 } });

    expect(params.rsi).toEqual({ period: 21 });
  });
});

describe("requestParams", () => {
  it("没有参数的指标不发空对象", () => {
    expect(requestParams({ macd: { fast: 6 }, rsi: {} })).toEqual({ macd: { fast: 6 } });
  });
});

describe("indicatorTitle", () => {
  it("标题带上当前参数，顺序按目录声明的顺序", () => {
    expect(indicatorTitle(MACD, { fast: 12, slow: 26, signal: 9 })).toBe("MACD 12,26,9");
    expect(indicatorTitle(RSI, { period: 14 })).toBe("RSI 14");
    expect(indicatorTitle(BOLLINGER, { period: 20, num_std: 2 })).toBe("BOLL 20,2");
  });
});

describe("indicatorRows", () => {
  /** 三根 K 线的时间：指标序列只覆盖后两根（第一根在热身期）。 */
  const ISO = ["2023-11-14T22:13:20Z", "2023-11-14T23:13:20Z", "2023-11-15T00:13:20Z"];
  const times = ISO.map((value) => Math.floor(Date.parse(value) / 1000));

  it("按 K 线时间轴逐根对齐，热身期留 null 而不是丢掉", () => {
    const rows = indicatorRows(
      [
        { time: ISO[1], values: { rsi: "58.21" } },
        { time: ISO[2], values: { rsi: "61.40" } },
      ],
      ["rsi"],
      times,
    );

    expect(rows.map((row) => row.time)).toEqual(times);
    expect(rows.map((row) => row.values.rsi)).toEqual([null, 58.21, 61.4]);
  });

  it("多列指标各自取自己的列，缺列也是 null", () => {
    const rows = indicatorRows(
      [{ time: ISO[1], values: { macd: "1.5", signal: null, hist: "0.5" } }],
      ["macd", "signal", "hist"],
      times,
    );

    expect(rows[1].values).toEqual({ macd: 1.5, signal: null, hist: 0.5 });
  });

  it("接口没给这个指标时整列都是 null，不补造数值", () => {
    const rows = indicatorRows(undefined, ["rsi"], times);

    expect(rows).toHaveLength(3);
    expect(rows.every((row) => row.values.rsi === null)).toBe(true);
  });

  it("时间解析不了的点直接丢掉，不占一行", () => {
    const rows = indicatorRows(
      [
        { time: "不是时间", values: { rsi: "50" } },
        { time: ISO[1], values: { rsi: "61.40" } },
      ],
      ["rsi"],
      times,
    );

    expect(rows.map((row) => row.values.rsi)).toEqual([null, 61.4, null]);
  });
});

describe("seriesByName", () => {
  it("按名字取序列；没有这个指标时返回 undefined", () => {
    const series = [seriesFor("rsi", [])];

    expect(seriesByName(series, "rsi")?.name).toBe("rsi");
    expect(seriesByName(series, "macd")).toBeUndefined();
  });
});
