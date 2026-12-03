import { describe, expect, it } from "vitest";

import type { InstrumentAnalysisCandle } from "./api";
import {
  axisTimeLabel,
  candleRows,
  chartTimestamp,
  gapBandPixels,
  gapSpans,
  isDailySeries,
  overlayValues,
  priceDigits,
  RANGE_PRESETS,
  rangeWindow,
  readoutAt,
  readoutTimeLabel,
  referenceLines,
  shouldApplyPreset,
  utcTimeLabel,
  valueByTime,
} from "./chart-view";

function candle(
  openTime: string,
  open: string,
  high: string,
  low: string,
  close: string,
  volume = "100",
): InstrumentAnalysisCandle {
  return {
    open_time: openTime,
    open,
    high,
    low,
    close,
    volume,
    is_closed: true,
    data_source: "okx_swap",
  };
}

const DAY = 24 * 60 * 60;

describe("chartTimestamp", () => {
  it("ISO 时间转成秒级时间戳", () => {
    expect(chartTimestamp("2026-06-01T16:00:00Z")).toBe(
      Math.floor(Date.parse("2026-06-01T16:00:00Z") / 1000),
    );
  });

  it("无法解析时返回 null", () => {
    expect(chartTimestamp("")).toBeNull();
    expect(chartTimestamp("not-a-time")).toBeNull();
  });
});

describe("valueByTime", () => {
  it("按时间建索引，解析不出时间的点丢弃", () => {
    const map = valueByTime([
      { time: "2026-06-02T00:00:00Z", value: "101.5" },
      { time: "坏时间", value: "999" },
    ]);

    expect(map.get("2026-06-02T00:00:00Z")).toBe("101.5");
    expect(map.size).toBe(1);
  });
});

describe("overlayValues", () => {
  it("只取 MA20 与 MA60，缺失时为空表", () => {
    const values = overlayValues([
      {
        name: "MA20",
        points: [{ time: "2026-06-02T00:00:00Z", value: "101.5" }],
      },
      {
        name: "MA60",
        points: [{ time: "2026-06-02T00:00:00Z", value: "99.25" }],
      },
      {
        name: "OTHER",
        points: [{ time: "2026-06-02T00:00:00Z", value: "1" }],
      },
    ]);

    expect(values.ma20.get("2026-06-02T00:00:00Z")).toBe("101.5");
    expect(values.ma60.get("2026-06-02T00:00:00Z")).toBe("99.25");

    const empty = overlayValues([]);
    expect(empty.ma20.size).toBe(0);
    expect(empty.ma60.size).toBe(0);
  });
});

describe("candleRows", () => {
  it("跳过价格解析不出来的行，并保留源码下标", () => {
    const rows = candleRows([
      candle("2026-06-02T00:00:00Z", "100", "103", "99", "102"),
      candle("2026-06-03T00:00:00Z", "102", "坏", "98", "99"),
      candle("2026-06-04T00:00:00Z", "99", "101", "97", "100"),
    ]);

    expect(rows).toHaveLength(2);
    expect(rows.map((row) => row.index)).toEqual([0, 2]);
    expect(rows.map((row) => row.time)).toEqual([
      chartTimestamp("2026-06-02T00:00:00Z"),
      chartTimestamp("2026-06-04T00:00:00Z"),
    ]);
  });

  it("按时间升序输出：图表要求时间递增", () => {
    const rows = candleRows([
      candle("2026-06-04T00:00:00Z", "99", "101", "97", "100"),
      candle("2026-06-02T00:00:00Z", "100", "103", "99", "102"),
    ]);

    expect(rows.map((row) => row.index)).toEqual([1, 0]);
  });

  it("成交量缺失按 0 处理，不影响 K 线本身", () => {
    const rows = candleRows([candle("2026-06-02T00:00:00Z", "100", "103", "99", "102", "")]);

    expect(rows[0].volume).toBe(0);
  });
});

describe("priceDigits", () => {
  it("高价标的两位小数", () => {
    expect(priceDigits(["29.16", "37.12"])).toBe(2);
    expect(priceDigits(["231.42"])).toBe(2);
  });

  it("低价标的按最小收盘价补位数", () => {
    expect(priceDigits(["0.5", "0.6"])).toBe(3);
    expect(priceDigits(["0.0123", "0.02"])).toBe(4);
  });

  it("没有可用数值时退回两位", () => {
    expect(priceDigits([])).toBe(2);
    expect(priceDigits(["0", "坏值"])).toBe(2);
  });
});

describe("isDailySeries", () => {
  it("相邻间隔不短于一天即为日线", () => {
    expect(
      isDailySeries([
        candle("2026-06-02T00:00:00Z", "100", "103", "99", "102"),
        candle("2026-06-03T00:00:00Z", "102", "104", "98", "99"),
      ]),
    ).toBe(true);
  });

  it("出现更短的间隔即为日内", () => {
    expect(
      isDailySeries([
        candle("2026-06-02T00:00:00Z", "100", "103", "99", "102"),
        candle("2026-06-02T01:00:00Z", "102", "104", "98", "99"),
      ]),
    ).toBe(false);
  });

  it("只有一根时按日线处理", () => {
    expect(isDailySeries([candle("2026-06-02T00:00:00Z", "100", "103", "99", "102")])).toBe(
      true,
    );
  });
});

describe("utcTimeLabel", () => {
  it("16:00Z 是 OKX 日线的边界，按 UTC 显示仍是当日", () => {
    // 1788969600 = 2026-09-09T16:00:00Z，库里那根日线的 open_time 就是它。
    expect(utcTimeLabel(1788969600, false)).toBe("2026-09-09");
    expect(utcTimeLabel(1788969600)).toBe("2026-09-09 16:00");
  });

  it("00:00Z 按当日显示，不提前一天", () => {
    expect(utcTimeLabel(chartTimestamp("2026-09-10T00:00:00Z") as number, false)).toBe(
      "2026-09-10",
    );
  });

  it("跨月那根仍算当月", () => {
    expect(utcTimeLabel(chartTimestamp("2026-09-30T16:00:00Z") as number, false)).toBe(
      "2026-09-30",
    );
  });

  it("跨年那根仍算当年", () => {
    expect(utcTimeLabel(chartTimestamp("2026-12-31T16:00:00Z") as number, false)).toBe(
      "2026-12-31",
    );
  });
});

describe("axisTimeLabel", () => {
  it("日线标签只到月日，按 UTC", () => {
    // 16:00 UTC 是北京时间次日 00:00；按 UTC 渲染才对得上库里的 09-09。
    expect(axisTimeLabel(1788969600, true)).toBe("09-09");
  });

  it("日内标签带小时分钟，按 UTC", () => {
    expect(axisTimeLabel(1788969600, false)).toBe("09-09 16:00");
  });
});

describe("readoutTimeLabel", () => {
  it("读数条在时间后面显式标 UTC", () => {
    expect(readoutTimeLabel(1788969600, true)).toBe("2026-09-09 UTC");
    expect(readoutTimeLabel(1788969600, false)).toBe("2026-09-09 16:00 UTC");
  });
});

describe("readoutAt", () => {
  const candles = [
    candle("2026-06-02T00:00:00Z", "100", "103", "99", "102", "7524.64"),
    candle("2026-06-03T00:00:00Z", "102", "104", "98", "99", "10000"),
  ];
  const overlays = overlayValues([
    {
      name: "MA20",
      points: [
        { time: "2026-06-02T00:00:00Z", value: "100.5" },
        { time: "2026-06-03T00:00:00Z", value: "101.5" },
      ],
    },
  ]);

  it("读出悬停那一根的时间、四价、涨跌、量与均线", () => {
    const readout = readoutAt(candles, 1, overlays, { digits: 2, daily: true });

    expect(readout).toEqual({
      time: "2026-06-03 UTC",
      open: "102.00",
      high: "104.00",
      low: "98.00",
      close: "99.00",
      changePct: "-2.94%",
      tone: "down",
      volume: "10,000",
      ma20: "101.50",
      ma60: "—",
    });
  });

  it("第一根以开盘价作为前值，涨跌为 0", () => {
    const readout = readoutAt([candles[0]], 0, overlayValues([]), { digits: 2, daily: true });

    expect(readout?.changePct).toBe("+2.00%");
    expect(readout?.tone).toBe("up");
    expect(readout?.volume).toBe("7,525");
    expect(readout?.ma20).toBe("—");
  });

  it("下标越界时返回 null", () => {
    expect(readoutAt(candles, 5, overlays, { digits: 2, daily: true })).toBeNull();
  });
});

describe("rangeWindow", () => {
  it("1 月 / 3 月 / 6 月分别给出最近 22 / 66 / 130 根", () => {
    expect(rangeWindow(182, 22)).toEqual({ from: 160, to: 182 });
    expect(rangeWindow(182, 66)).toEqual({ from: 116, to: 182 });
    expect(rangeWindow(182, 130)).toEqual({ from: 52, to: 182 });
  });

  it("「全部」与样本不足时返回 null，交给 fitContent()", () => {
    expect(rangeWindow(182, 0)).toBeNull();
    expect(rangeWindow(10, 22)).toBeNull();
    expect(rangeWindow(0, 22)).toBeNull();
  });

  it("预设与验收标准里的四档一一对应", () => {
    expect(RANGE_PRESETS.map((preset) => [preset.key, preset.label, preset.bars])).toEqual([
      ["1m", "1 月", 22],
      ["3m", "3 月", 66],
      ["6m", "6 月", 130],
      ["all", "全部", 0],
    ]);
  });
});

describe("gapSpans", () => {
  const candles = [
    candle("2026-06-02T00:00:00Z", "100", "103", "99", "102"),
    candle("2026-06-03T00:00:00Z", "102", "104", "98", "99"),
    candle("2026-06-11T00:00:00Z", "99", "101", "97", "100"),
  ];
  const stamps = candles.map((row) => chartTimestamp(row.open_time) as number);

  it("缺口落在两根 K 线之间时取两侧的时间", () => {
    const spans = gapSpans(candles, [
      { start: "2026-06-04T00:00:00Z", end: "2026-06-11T00:00:00Z", missing: 7 },
    ]);

    expect(spans).toHaveLength(1);
    expect(spans[0].fromTime).toBe(stamps[1]);
    expect(spans[0].toTime).toBe(stamps[2]);
    expect(spans[0].missing).toBe(7);
  });

  it("缺口在最早一根之前时左侧为 null", () => {
    const spans = gapSpans(candles, [
      { start: "2026-05-01T00:00:00Z", end: "2026-06-01T00:00:00Z", missing: 30 },
    ]);

    expect(spans[0].fromTime).toBeNull();
    expect(spans[0].toTime).toBe(stamps[0]);
  });

  it("缺口在最新一根之后时右侧为 null", () => {
    const spans = gapSpans(candles, [
      { start: "2026-12-01T00:00:00Z", end: "2026-12-05T00:00:00Z", missing: 4 },
    ]);

    expect(spans[0].fromTime).toBe(stamps[2]);
    expect(spans[0].toTime).toBeNull();
  });

  it("时间解析不出来或区间为空的缺口不画", () => {
    expect(
      gapSpans(candles, [
        { start: "坏时间", end: "2026-06-11T00:00:00Z", missing: 2 },
        { start: "2026-06-11T00:00:00Z", end: "2026-06-04T00:00:00Z", missing: 2 },
      ]),
    ).toEqual([]);
  });

  it("没有 K 线时不产生缺口带", () => {
    expect(
      gapSpans([], [{ start: "2026-06-04T00:00:00Z", end: "2026-06-11T00:00:00Z", missing: 7 }]),
    ).toEqual([]);
  });
});

describe("gapBandPixels", () => {
  it("宽度够时按两侧 K 线各让半个柱宽", () => {
    expect(gapBandPixels("g", 3, 100, 300, 10)).toEqual({
      key: "g",
      missing: 3,
      left: 105,
      width: 190,
    });
  });

  it("两侧 K 线相邻时保留一条固定宽度的可见标记带", () => {
    expect(gapBandPixels("g", 7, 100, 110, 10)).toEqual({
      key: "g",
      missing: 7,
      left: 93,
      width: 24,
    });
  });

  it("坐标不可用时返回 null", () => {
    expect(gapBandPixels("g", 1, Number.NaN, 100, 10)).toBeNull();
  });
});

describe("chartTimestamp 与日线的配合", () => {
  it("日线间隔为 86400 秒", () => {
    const first = chartTimestamp("2026-06-02T00:00:00Z") as number;
    const second = chartTimestamp("2026-06-03T00:00:00Z") as number;
    expect(second - first).toBe(DAY);
  });
});


describe("referenceLines", () => {
  const colors = { cost: "#14b8a6", last: "#121216", high20: "#f59e0b", low20: "#0ea5e9" };
  /** `/api/instruments/ASTS-USDT-SWAP/analysis` 的实测值。 */
  const asts = { last: "29.16", high20: "37.12", low20: "22.35" };

  it("三条线的价格原样取自接口，标题与线型固定", () => {
    const lines = referenceLines(asts, colors);

    expect(lines).toEqual([
      { key: "last", price: 29.16, title: "最新", color: colors.last, style: "dashed" },
      { key: "high20", price: 37.12, title: "20日高", color: colors.high20, style: "dotted" },
      { key: "low20", price: 22.35, title: "20日低", color: colors.low20, style: "dotted" },
    ]);
  });

  it("参考位缺失或不是数字时那条线不画", () => {
    expect(referenceLines({ last: "29.16", high20: null, low20: undefined }, colors)).toEqual([
      { key: "last", price: 29.16, title: "最新", color: colors.last, style: "dashed" },
    ]);
    expect(referenceLines({ last: "29.16", high20: "坏值" }, colors)).toHaveLength(1);
  });

  it("没有参考位时不画任何参考线", () => {
    expect(referenceLines(null, colors)).toEqual([]);
    expect(referenceLines({}, colors)).toEqual([]);
  });
});


describe("shouldApplyPreset", () => {
  it("首次拿到数据时应用预设", () => {
    expect(shouldApplyPreset(null, "ASTS-USDT-SWAP:1d")).toBe(true);
  });

  it("同一条序列的数据刷新不重置视窗", () => {
    // 同步轮询回来的新对象、量均线回包都会换 props 引用，但序列键不变。
    expect(shouldApplyPreset("ASTS-USDT-SWAP:1d", "ASTS-USDT-SWAP:1d")).toBe(false);
  });

  it("换周期或换标的时重新应用预设", () => {
    expect(shouldApplyPreset("ASTS-USDT-SWAP:1d", "ASTS-USDT-SWAP:4h")).toBe(true);
    expect(shouldApplyPreset("ASTS-USDT-SWAP:1d", "MSFT-USDT-SWAP:1d")).toBe(true);
  });
});
